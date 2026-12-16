/**
 * Derived facts a skill row/card shows — pure, no JSX, so zero-suppression,
 * pluralisation, provenance copy and attention tone are unit-testable without
 * mounting anything (the `lib/{kind}-card.ts` convention).
 *
 * The vocabulary here is the plain-language one: a user reads "Waiting for the
 * safety check", never `scan_status=pending`.
 */

import type { Skill, SkillSource, ScanStatus } from '../api/skills';

export type SkillBadgeTone = 'good' | 'warn' | 'danger';

export interface SkillStatusSpec {
  label: string;
  tone: SkillBadgeTone;
  /** One sentence a row or a report can show under the badge. */
  hint: string;
}

/** The three scan states, in the copy the demo prescribes. `pending` is a
 *  `warning` tone rather than neutral on purpose: a skill that has not passed
 *  the check yet cannot be attached, which is a real (if temporary)
 *  consequence, and a neutral pill reads as "nothing to see here". */
export const SKILL_STATUS: Record<ScanStatus, SkillStatusSpec> = {
  clean: {
    label: 'Checked',
    tone: 'good',
    hint: 'This skill passed the safety check and agents can use it.',
  },
  pending: {
    label: 'Checking…',
    tone: 'warn',
    hint: 'Waiting for the safety check — usually under a minute.',
  },
  quarantined: {
    label: 'Quarantined',
    tone: 'danger',
    hint: 'Tamtree blocked this skill, so no agent can attach it.',
  },
};

export function skillStatus(status: ScanStatus): SkillStatusSpec {
  return SKILL_STATUS[status] ?? SKILL_STATUS.pending;
}

/** True when the upstream repo has moved since this copy was imported. Only
 *  git-imported skills can ever say this — everything else has no upstream. */
export function hasUpdateAvailable(skill: Skill): boolean {
  return skill.source?.kind === 'git' && skill.source.upstream_state === 'update_available';
}

/**
 * "github.com/blader/humanizer" out of a clone URL. Deliberately forgiving:
 * the stored URL is whatever the user pasted minus its userinfo, so a bad one
 * falls back to itself rather than throwing on a page that only wants to name
 * where the content came from.
 */
export function repoLabel(url: string | null | undefined): string {
  if (!url) return '';
  try {
    const parsed = new URL(url);
    const path = parsed.pathname.replace(/\.git$/, '').replace(/^\/+|\/+$/g, '');
    return path ? `${parsed.host}/${path}` : parsed.host;
  } catch {
    return url;
  }
}

/**
 * The provenance line — "where did this come from". Returns `null` for skills
 * written here, which is the default and needs no line of its own: absence of
 * a provenance line *is* "you wrote this".
 */
export function provenanceLabel(source: SkillSource | null): string | null {
  if (!source) return null;
  switch (source.kind) {
    case 'git': {
      const repo = repoLabel(source.repo_url);
      return repo ? `from Git: ${repo}` : 'from Git';
    }
    case 'generated':
      return 'AI-generated';
    case 'template':
      return 'from a template';
    case 'upload':
      return 'uploaded';
    case 'paste':
      return 'pasted';
    case 'inline':
      return null;
  }
}

/**
 * The source as a table column says it: the kind alone — "Git", "Pasted",
 * "Written here". A column is no place for `provenanceLabel`'s repository: a
 * local clone's path is 80 characters, and a no-wrap column that long pushes
 * every column after it off the frame. The full line goes in the cell's tooltip.
 */
export function sourceKindLabel(source: SkillSource | null): string {
  switch (source?.kind) {
    case 'git':
      return 'Git';
    case 'generated':
      return 'AI-generated';
    case 'template':
      return 'Template';
    case 'upload':
      return 'Uploaded';
    case 'paste':
      return 'Pasted';
    default:
      return 'Written here';
  }
}

/**
 * "attached to 3 published agents" / "not attached to a published agent yet".
 * The caller never guesses a plural, and a zero is spelled out rather than
 * rendered as "0 agents", which reads like a measurement of nothing.
 *
 * issues-manual #6: "published" is load-bearing, not decoration — the count
 * behind this label (`attached_agents`, `skills_api.py`'s `_ATTACHED_AGENTS_SQL`)
 * only counts an agent whose *active/published* version pins the skill. A
 * crew member with an inline skill reference, a pipeline node, or a draft
 * agent version all use the skill and none of them are in this number — the
 * word here is what stops that gap from reading as "nothing else uses this".
 */
export function attachmentLabel(count: number): string {
  if (count <= 0) return 'not attached to a published agent yet';
  return `attached to ${count} published agent${count === 1 ? '' : 's'}`;
}

/** The card border tone. A blocked skill is a real problem; one still being
 *  checked is not, so it stays neutral — the badge already says so. */
export function skillAttentionTone(skill: Skill): 'neutral' | 'warn' | 'danger' {
  if (skill.scan_status === 'quarantined') return 'danger';
  if (skill.scan_findings.some((finding) => finding.severity === 'warn')) return 'warn';
  return 'neutral';
}

export type SkillFilter = 'all' | 'clean' | 'pending' | 'quarantined' | 'updates';

export const SKILL_FILTER_OPTIONS: { value: SkillFilter; label: string }[] = [
  { value: 'all', label: 'Any status' },
  { value: 'clean', label: 'Ready' },
  { value: 'pending', label: 'Being checked' },
  { value: 'quarantined', label: 'Quarantined' },
  { value: 'updates', label: 'Update available' },
];

export function matchesSkillFilter(skill: Skill, filter: SkillFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'updates') return hasUpdateAvailable(skill);
  return skill.scan_status === filter;
}

export function matchesSkillSearch(skill: Skill, needle: string): boolean {
  if (!needle) return true;
  return `${skill.name} ${skill.description}`.toLowerCase().includes(needle);
}

/** Whether the list query should keep polling: the async scan lands within
 *  seconds, and "Checking…" should resolve without a manual refresh. */
export function anyScanPending(skills: Skill[]): boolean {
  return skills.some((skill) => skill.scan_status === 'pending');
}

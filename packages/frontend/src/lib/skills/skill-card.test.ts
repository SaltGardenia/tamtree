import { describe, expect, it } from 'vitest';

import {
  anyScanPending,
  attachmentLabel,
  hasUpdateAvailable,
  matchesSkillFilter,
  matchesSkillSearch,
  provenanceLabel,
  repoLabel,
  sourceKindLabel,
  skillAttentionTone,
  skillStatus,
} from './skill-card';
import type { Skill, SkillSource } from '../api/skills';

const skill = (overrides: Partial<Skill> = {}): Skill => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'humanizer',
  description: 'Rewrite AI-sounding prose.',
  content_md: '---\nname: humanizer\ndescription: x\n---\n\nbody',
  version: 3,
  skill_version_id: '01980000-0000-7000-8000-0000000000a1',
  scan_status: 'clean',
  scan_findings: [],
  created_at: '2026-08-01T10:00:00Z',
  updated_at: '2026-08-05T10:00:00Z',
  attached_agents: 2,
  source: null,
  ...overrides,
});

const gitSource = (overrides: Partial<SkillSource> = {}): SkillSource => ({
  kind: 'git',
  repo_url: 'https://github.com/blader/humanizer.git',
  repo_ref: '',
  repo_path: '',
  upstream_state: 'current',
  last_checked_at: '2026-08-05T10:00:00Z',
  credential_bound: false,
  credential_name: null,
  ...overrides,
});

describe('skillStatus', () => {
  it('speaks plain language, never the enum', () => {
    expect(skillStatus('clean').label).toBe('Checked');
    expect(skillStatus('pending').label).toBe('Checking…');
    expect(skillStatus('quarantined').label).toBe('Quarantined');
  });

  it('reserves the critical tone for the one state that blocks attaching', () => {
    expect(skillStatus('quarantined').tone).toBe('danger');
    expect(skillStatus('clean').tone).toBe('good');
    expect(skillStatus('pending').tone).toBe('warn');
  });
});

describe('hasUpdateAvailable', () => {
  it('is true only for a git skill whose upstream moved', () => {
    expect(hasUpdateAvailable(skill({ source: gitSource({ upstream_state: 'update_available' }) }))).toBe(true);
    expect(hasUpdateAvailable(skill({ source: gitSource() }))).toBe(false);
    expect(hasUpdateAvailable(skill({ source: gitSource({ upstream_state: 'unknown' }) }))).toBe(false);
    expect(hasUpdateAvailable(skill())).toBe(false);
  });

  it('never fires for a non-git source, whatever its stored state says', () => {
    const source: SkillSource = {
      kind: 'paste',
      repo_url: null,
      repo_ref: null,
      repo_path: null,
      upstream_state: 'update_available',
      last_checked_at: null,
      credential_bound: false,
      credential_name: null,
    };
    expect(hasUpdateAvailable(skill({ source }))).toBe(false);
  });
});

describe('repoLabel', () => {
  it('reduces a clone URL to host and path', () => {
    expect(repoLabel('https://github.com/blader/humanizer.git')).toBe('github.com/blader/humanizer');
    expect(repoLabel('https://gitlab.com/team/skills/')).toBe('gitlab.com/team/skills');
  });

  it('falls back to the raw string rather than throwing', () => {
    expect(repoLabel('not a url')).toBe('not a url');
    expect(repoLabel(null)).toBe('');
  });
});

describe('provenanceLabel', () => {
  it('names every non-inline origin', () => {
    expect(provenanceLabel(gitSource())).toBe('from Git: github.com/blader/humanizer');
    expect(provenanceLabel({ ...gitSource(), repo_url: null })).toBe('from Git');
    for (const [kind, expected] of [
      ['generated', 'AI-generated'],
      ['template', 'from a template'],
      ['upload', 'uploaded'],
      ['paste', 'pasted'],
    ] as const) {
      expect(provenanceLabel({ ...gitSource(), kind, repo_url: null })).toBe(expected);
    }
  });

  it('says nothing for a skill written here', () => {
    expect(provenanceLabel(null)).toBeNull();
    expect(provenanceLabel({ ...gitSource(), kind: 'inline' })).toBeNull();
  });
});

describe('attachmentLabel', () => {
  it('pluralises at the call site and never renders a zero count', () => {
    expect(attachmentLabel(0)).toBe('not attached to a published agent yet');
    expect(attachmentLabel(1)).toBe('attached to 1 published agent');
    expect(attachmentLabel(4)).toBe('attached to 4 published agents');
  });
});

describe('skillAttentionTone', () => {
  it('is critical when blocked, warning on an advisory finding, else neutral', () => {
    expect(skillAttentionTone(skill({ scan_status: 'quarantined' }))).toBe('danger');
    expect(
      skillAttentionTone(
        skill({ scan_findings: [{ rule: 'weak_description', detail: 'x', severity: 'warn' }] }),
      ),
    ).toBe('warn');
    expect(
      skillAttentionTone(
        skill({ scan_findings: [{ rule: 'external_urls', detail: 'x', severity: 'info' }] }),
      ),
    ).toBe('neutral');
    expect(skillAttentionTone(skill())).toBe('neutral');
  });
});

describe('filtering and search', () => {
  it('matches each status facet', () => {
    expect(matchesSkillFilter(skill(), 'all')).toBe(true);
    expect(matchesSkillFilter(skill(), 'clean')).toBe(true);
    expect(matchesSkillFilter(skill({ scan_status: 'pending' }), 'clean')).toBe(false);
    expect(matchesSkillFilter(skill({ scan_status: 'quarantined' }), 'quarantined')).toBe(true);
  });

  it('matches the update facet only on a moved upstream', () => {
    expect(matchesSkillFilter(skill({ source: gitSource({ upstream_state: 'update_available' }) }), 'updates')).toBe(true);
    expect(matchesSkillFilter(skill(), 'updates')).toBe(false);
  });

  it('searches name and description, case-folded', () => {
    expect(matchesSkillSearch(skill(), 'human')).toBe(true);
    expect(matchesSkillSearch(skill(), 'prose')).toBe(true);
    expect(matchesSkillSearch(skill(), 'nothing')).toBe(false);
    expect(matchesSkillSearch(skill(), '')).toBe(true);
  });
});

describe('anyScanPending', () => {
  it('drives the poll and stops as soon as nothing is pending', () => {
    expect(anyScanPending([skill(), skill({ scan_status: 'pending' })])).toBe(true);
    expect(anyScanPending([skill(), skill({ scan_status: 'quarantined' })])).toBe(false);
    expect(anyScanPending([])).toBe(false);
  });
});

describe('sourceKindLabel', () => {
  it('names the kind only, never the repository', () => {
    expect(sourceKindLabel(gitSource())).toBe('Git');
    expect(sourceKindLabel({ ...gitSource(), kind: 'paste' })).toBe('Pasted');
    expect(sourceKindLabel({ ...gitSource(), kind: 'inline' })).toBe('Written here');
    expect(sourceKindLabel(null)).toBe('Written here');
  });
});

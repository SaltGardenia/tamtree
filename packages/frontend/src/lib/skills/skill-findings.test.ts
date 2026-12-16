import { describe, expect, it } from 'vitest';

import {
  findingCopy,
  orderFindings,
  SKILL_FINDING_COPY,
  skillRating,
  WHAT_WE_CHECKED,
} from './skill-findings';
import type { ScanFinding } from '../api/skills';

const finding = (rule: string, severity: ScanFinding['severity'] = 'block'): ScanFinding => ({
  rule,
  detail: `server detail for ${rule}`,
  severity,
});

/**
 * Every rule the scanner can put on a skill version. Copied by hand from the
 * two modules that construct `ScanFinding`s — keep it in step with them:
 *
 *   packages/ai/tamtree_ai/skillscan.py
 *     `_SECRET_PATTERNS` (the seven secret families), plus `size`,
 *     `assigned_secret`, `high_entropy`, `near_threshold_entropy`,
 *     `weak_description`, `large_body`, `external_urls`
 *   packages/server/tamtree_server/skillscan_gateway.py
 *     `injection` (block) and `injection_suspect` (warn)
 */
const BACKEND_RULES = [
  'private_key',
  'aws_access_key_id',
  'github_token',
  'slack_token',
  'openai_api_key',
  'google_api_key',
  'jwt',
  'size',
  'assigned_secret',
  'high_entropy',
  'near_threshold_entropy',
  'weak_description',
  'large_body',
  'external_urls',
  'injection',
  'injection_suspect',
];

describe('SKILL_FINDING_COPY', () => {
  it('covers every rule the backend can emit', () => {
    const missing = BACKEND_RULES.filter((rule) => !(rule in SKILL_FINDING_COPY));
    expect(missing).toEqual([]);
  });

  it('carries no entries for rules that do not exist', () => {
    const extra = Object.keys(SKILL_FINDING_COPY).filter((rule) => !BACKEND_RULES.includes(rule));
    expect(extra).toEqual([]);
  });

  it('says what happened, why it matters and what to do, for every rule', () => {
    for (const rule of BACKEND_RULES) {
      const copy = SKILL_FINDING_COPY[rule];
      expect(copy.headline.length).toBeGreaterThan(0);
      expect(copy.explanation.length).toBeGreaterThan(20);
      expect(copy.action.length).toBeGreaterThan(0);
    }
  });

  it('no rule ever offers a way past a block', () => {
    // Deliberately not a blanket ban on the word "override": `injection`'s
    // explanation has to say that the *content* tries to override the agent's
    // instructions, which is the finding. What must never appear is an
    // affordance — copy telling the reader they can go ahead regardless.
    const offersAWayRound =
      /(attach|use|proceed|continue|save|publish)\s+(it\s+)?anyway|bypass|skip the (safety )?check|override the (block|check|scan)|mark (it )?as safe|allow it through/i;
    for (const rule of BACKEND_RULES) {
      const copy = SKILL_FINDING_COPY[rule];
      const text = `${copy.headline} ${copy.explanation} ${copy.action}`;
      expect(text, `copy for ${rule}`).not.toMatch(offersAWayRound);
    }
  });
});

describe('findingCopy', () => {
  it('falls back to the server detail for a rule it has never heard of', () => {
    const copy = findingCopy(finding('some_future_check'));
    expect(copy.explanation).toBe('server detail for some_future_check');
    expect(copy.headline).toBe('some future check');
  });
});

describe('skillRating', () => {
  it('derives the four ratings from status plus the advisory tier', () => {
    expect(skillRating('quarantined', []).label).toBe('Blocked');
    expect(skillRating('pending', []).label).toBe('Being checked…');
    expect(skillRating('clean', [finding('weak_description', 'warn')]).label).toBe('Use with care');
    expect(skillRating('clean', [finding('external_urls', 'info')]).label).toBe('Looks safe');
    expect(skillRating('clean', []).label).toBe('Looks safe');
  });

  it('lets an advisory finding downgrade the wording but never the verdict', () => {
    // A warn on a clean skill is "use with care", not "blocked" — the whole
    // point is that advisory findings cannot gate anything.
    const caution = skillRating('clean', [finding('near_threshold_entropy', 'warn')]);
    expect(caution.rating).toBe('caution');
    expect(caution.tone).toBe('warn');
    expect(caution.summary).toMatch(/agents can attach it/i);
  });

  it('a blocked skill says so without offering a way round it', () => {
    const blocked = skillRating('quarantined', [finding('injection')]);
    expect(blocked.tone).toBe('error');
    expect(blocked.summary).toMatch(/can’t be attached/);
    expect(blocked.summary).not.toMatch(/override|anyway/i);
  });

  it('quarantine wins even when the findings are all advisory', () => {
    // Shouldn't happen — but the status the server decided is the authority,
    // never a client-side recount of the findings.
    expect(skillRating('quarantined', [finding('external_urls', 'info')]).rating).toBe('blocked');
  });
});

describe('orderFindings', () => {
  it('reads blocking first, then advisory, then informational', () => {
    const ordered = orderFindings([
      finding('external_urls', 'info'),
      finding('weak_description', 'warn'),
      finding('injection', 'block'),
    ]);
    expect(ordered.map((f) => f.rule)).toEqual(['injection', 'weak_description', 'external_urls']);
  });

  it('does not mutate its input', () => {
    const input = [finding('external_urls', 'info'), finding('injection', 'block')];
    orderFindings(input);
    expect(input[0].rule).toBe('external_urls');
  });
});

describe('WHAT_WE_CHECKED', () => {
  it('names each family of check in the user’s terms', () => {
    expect(WHAT_WE_CHECKED).toHaveLength(5);
    expect(WHAT_WE_CHECKED.join(' ')).toMatch(/passwords/i);
    expect(WHAT_WE_CHECKED.join(' ')).toMatch(/hidden instructions/i);
    expect(WHAT_WE_CHECKED.join(' ')).toMatch(/size limits/i);
  });
});

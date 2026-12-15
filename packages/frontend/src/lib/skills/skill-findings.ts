/**
 * The safety report's vocabulary: an overall rating derived from the scan, and
 * one plain-language explanation per rule the scanner can emit (the
 * `CREW_LINT_COPY` single-source pattern).
 *
 * The server's `detail` strings are written for someone who already knows what
 * an entropy threshold is. These are written for the person who has to decide
 * what to do next, so every entry says three things: what was found, why it
 * matters, and what to do about it.
 *
 * **No entry offers a way past a block.** Quarantine is fail-closed:
 * there is no override endpoint, so there must be no copy implying one.
 * The only route out of `Blocked` is "change the content and save".
 */

import type { ScanFinding, ScanStatus } from '../api/skills';

export type SkillRating = 'blocked' | 'checking' | 'caution' | 'safe';

export interface SkillRatingSpec {
  rating: SkillRating;
  label: string;
  /** `Notice` tone — error for blocked, warning for caution, and so on. */
  tone: 'error' | 'warn' | 'info' | 'success';
  summary: string;
}

const RATINGS: Record<SkillRating, SkillRatingSpec> = {
  blocked: {
    rating: 'blocked',
    label: 'Blocked',
    tone: 'error',
    summary:
      'This skill can’t be attached to an agent. Tamtree found something in the content that it will not let an agent read.',
  },
  checking: {
    rating: 'checking',
    label: 'Being checked…',
    tone: 'info',
    summary:
      'The safety check is running — usually under a minute. Agents can attach this skill once it passes.',
  },
  caution: {
    rating: 'caution',
    label: 'Use with care',
    tone: 'warn',
    summary:
      'This skill passed and agents can attach it. There are a few things worth a look before you do.',
  },
  safe: {
    rating: 'safe',
    label: 'Looks safe',
    tone: 'success',
    summary: 'Nothing of concern turned up. Agents can attach this skill.',
  },
};

/**
 * The rating, from the status the server decided plus the advisory tier it
 * decided *separately*. Advisory findings never move `scan_status`, so
 * they can only ever downgrade `Looks safe` to `Use with care` — never to
 * `Blocked`, and never the other way around.
 */
export function skillRating(status: ScanStatus, findings: ScanFinding[]): SkillRatingSpec {
  if (status === 'quarantined') return RATINGS.blocked;
  if (status === 'pending') return RATINGS.checking;
  if (findings.some((finding) => finding.severity === 'warn')) return RATINGS.caution;
  return RATINGS.safe;
}

export interface FindingCopy {
  headline: string;
  explanation: string;
  /** What to do next. Never an override — see the module note. */
  action: string;
}

/**
 * Keyed by `ScanFinding.rule`. **Every rule `packages/ai/tamtree_ai/skillscan.py`
 * and `packages/server/tamtree_server/skillscan_gateway.py` can emit has an
 * entry here**, and a test asserts exactly that against the list of rule names
 * copied from those two modules. An unknown rule still renders — see
 * `findingCopy` — so a scanner that learns a new check ships safely ahead of
 * its copy.
 */
export const SKILL_FINDING_COPY: Record<string, FindingCopy> = {
  // --- block: secrets (skillscan.py `_SECRET_PATTERNS`) ---
  private_key: {
    headline: 'A private key is written into this skill',
    explanation:
      'The content contains a private key block. Anything an agent reads can end up in a model provider’s logs, so keys must never live in a skill.',
    action: 'Delete the key from the content and save. Then rotate that key — treat it as leaked.',
  },
  aws_access_key_id: {
    headline: 'An AWS access key is written into this skill',
    explanation:
      'The content contains something shaped exactly like an AWS access key ID. Anything an agent reads can end up in a model provider’s logs.',
    action:
      'Delete the key from the content and save. Store real credentials under Credentials and let a tool use them.',
  },
  github_token: {
    headline: 'A GitHub token is written into this skill',
    explanation:
      'The content contains something shaped exactly like a GitHub personal access token.',
    action: 'Delete it from the content and save, then revoke that token on GitHub.',
  },
  slack_token: {
    headline: 'A Slack token is written into this skill',
    explanation: 'The content contains something shaped exactly like a Slack API token.',
    action: 'Delete it from the content and save, then revoke that token in Slack.',
  },
  openai_api_key: {
    headline: 'An API key is written into this skill',
    explanation: 'The content contains something shaped exactly like an OpenAI-style API key.',
    action: 'Delete it from the content and save, then rotate that key with the provider.',
  },
  google_api_key: {
    headline: 'A Google API key is written into this skill',
    explanation: 'The content contains something shaped exactly like a Google API key.',
    action: 'Delete it from the content and save, then rotate that key in Google Cloud.',
  },
  jwt: {
    headline: 'A signed token is written into this skill',
    explanation:
      'The content contains a JSON Web Token. These usually carry an identity and an expiry, and they are not safe to hand to an agent.',
    action: 'Delete it from the content and save.',
  },
  assigned_secret: {
    headline: 'Something is assigned to a password or key',
    explanation:
      'A line assigns a long, random-looking value to a name like “api_key”, “password” or “token”. That is what a leaked credential looks like.',
    action:
      'Remove the value — a placeholder such as “your-api-key-here” is fine — and save to re-check.',
  },

  // --- block: shape and size ---
  size: {
    headline: 'This skill is too large',
    explanation:
      'A skill has to fit in the agent’s prompt alongside everything else, so there is a hard 64 KB limit on the whole document.',
    action: 'Split it into two smaller skills, or cut it down, and save to re-check.',
  },
  high_entropy: {
    headline: 'An unusually random-looking string',
    explanation:
      'The content contains a long run of random-looking characters. That is far more often a pasted credential than prose.',
    action:
      'If it is a credential, remove it and save. If it is genuinely part of the instructions — a hash or an example ID — shorten it or break it up.',
  },

  // --- block: guardrails (skillscan_gateway.py) ---
  injection: {
    headline: 'Hidden instructions',
    explanation:
      'This text tries to override your agents’ own instructions — the classic prompt-injection shape. Imported content is the usual source.',
    action: 'Remove the flagged wording and save to re-check.',
  },

  // --- warn: advisory (never blocks) ---
  injection_suspect: {
    headline: 'Wording that reads like an instruction override',
    explanation:
      'Some phrasing here resembles a prompt-injection attempt, but not strongly enough to block. Worth reading with your own eyes.',
    action:
      'Skim the flagged wording. If you wrote it and meant it, nothing needs to change — this never blocks anything.',
  },
  weak_description: {
    headline: 'Agents have little to go on',
    explanation:
      'The description is how an agent decides when to reach for a skill. A missing or one-word description means it will be picked at the wrong moments, or not at all.',
    action: 'Write a sentence or two under “When should agents use this?”.',
  },
  large_body: {
    headline: 'This skill is getting long',
    explanation:
      'It is past half the 64 KB limit. Long skills crowd out everything else in the prompt and tend to be followed less closely.',
    action: 'Consider splitting it into a couple of focused skills. Nothing is blocked either way.',
  },
  near_threshold_entropy: {
    headline: 'A string that looks unusual',
    explanation:
      'A run of characters here is random-looking, though not enough to block on. Double-check it isn’t a credential.',
    action: 'If it is a credential, remove it and save. Otherwise leave it — this never blocks.',
  },

  // --- info: inventory only ---
  external_urls: {
    headline: 'This skill points at outside content',
    explanation:
      'It names web addresses. Tamtree never fetches them for an agent, but it is worth knowing where a skill sends someone’s attention.',
    action: 'Nothing to do — this is here so the links aren’t a surprise.',
  },
};

/** Unknown rules render the server's own `detail` verbatim rather than
 *  disappearing: the scanner is allowed to learn a new check before this file
 *  hears about it, and a silently dropped finding is the worst outcome. */
export function findingCopy(finding: ScanFinding): FindingCopy {
  return (
    SKILL_FINDING_COPY[finding.rule] ?? {
      headline: finding.rule.replace(/_/g, ' '),
      explanation: finding.detail,
      action: 'Review the content and save to re-check.',
    }
  );
}

/** Findings ordered the way they should be read: what blocks first, then what
 *  to think about, then what is merely worth knowing. */
const SEVERITY_ORDER = { block: 0, warn: 1, info: 2 } as const;

export function orderFindings(findings: ScanFinding[]): ScanFinding[] {
  return [...findings].sort(
    (a, b) => (SEVERITY_ORDER[a.severity] ?? 3) - (SEVERITY_ORDER[b.severity] ?? 3),
  );
}

/** The static "what a scan actually looks at" list, in the user's terms. */
export const WHAT_WE_CHECKED = [
  'Leaked passwords, API keys and private keys',
  'Hidden instructions and prompt tricks aimed at your agents',
  'Unusually random strings that are usually pasted credentials',
  'Size limits, so one skill can’t crowd out everything else',
  'Links to content outside Tamtree',
];

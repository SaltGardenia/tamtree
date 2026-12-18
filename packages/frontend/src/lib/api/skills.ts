/**
 * Skills API mirrors (+ the v1.1 skills workstream): `/api/skills` CRUD,
 * version history and restore. Reusable prompt modules written as SKILL.md,
 * scanned before agents can attach them. Field names match the server's
 * Pydantic models — the JSON is the contract.
 *
 * Only the endpoints this UI actually consumes are mirrored here.
 */

import { api } from './api';

/** `block` quarantines; `warn`/`info` are advisory and never affect
 *  `scan_status`. Older stored findings carry no severity and the
 *  server defaults them to `block`, which is what they were. */
export type FindingSeverity = 'block' | 'warn' | 'info';

export interface ScanFinding {
  rule: string;
  detail: string;
  severity: FindingSeverity;
}

export type ScanStatus = 'pending' | 'clean' | 'quarantined';

export type SkillSourceKind = 'inline' | 'git' | 'upload' | 'paste' | 'template' | 'generated';

export type UpstreamState = 'unknown' | 'current' | 'update_available';

/** Where a skill came from. `null` on skills created before provenance
 *  was recorded — read as `inline`, because that is all we honestly know. */
export interface SkillSource {
  kind: SkillSourceKind;
  repo_url: string | null;
  repo_ref: string | null;
  repo_path: string | null;
  upstream_state: UpstreamState;
  last_checked_at: string | null;
  /** A stored credential was bound at import — the repository is a private one. */
  credential_bound: boolean;
  /** Its name, never a secret. `null` while `credential_bound` is true means the
   *  credential was deleted, and every fetch from here on 422s until the skill
   *  is re-imported with a current one. */
  credential_name: string | null;
}

export interface Skill {
  id: string;
  name: string;
  description: string;
  content_md: string;
  version: number;
  skill_version_id: string;
  scan_status: ScanStatus;
  scan_findings: ScanFinding[];
  created_at: string;
  updated_at: string;
  /** Agents whose *published* version pins one of this skill's versions. */
  attached_agents: number;
  source: SkillSource | null;
}

export interface SkillVersionSummary {
  version: number;
  skill_version_id: string;
  description: string;
  scan_status: ScanStatus;
  created_at: string;
  is_active: boolean;
}

export interface SkillVersionDetail extends SkillVersionSummary {
  content_md: string;
  scan_findings: ScanFinding[];
}

export interface SkillCreate {
  content_md: string;
  /** Client-declarable origins only — `git`/`template` are server-set, so a
   *  client can never forge a "from Git" trust cue (the server 422s). */
  origin?: Exclude<SkillSourceKind, 'git' | 'template'>;
}

export interface SkillUpdate {
  content_md: string;
}

export const listSkills = () => api<{ items: Skill[] }>('/api/skills');

export const createSkill = (body: SkillCreate) =>
  api<Skill>('/api/skills', { method: 'POST', body });

export const updateSkill = (id: string, body: SkillUpdate) =>
  api<Skill>(`/api/skills/${id}`, { method: 'PATCH', body });

export const deleteSkill = (id: string) => api<void>(`/api/skills/${id}`, { method: 'DELETE' });

export const listSkillVersions = (id: string) =>
  api<{ items: SkillVersionSummary[] }>(`/api/skills/${id}/versions`);

export const getSkillVersion = (id: string, version: number) =>
  api<SkillVersionDetail>(`/api/skills/${id}/versions/${version}`);

export const restoreSkillVersion = (id: string, version: number) =>
  api<Skill>(`/api/skills/${id}/versions/${version}/restore`, { method: 'POST' });

/* -- import ------------------------------------------------------------ */

/** The `git` source's config (`tamtree_nodes.skills.GitSkillSource`). `ref` is
 *  a branch or tag, `path` a folder inside the repository; both optional and
 *  sent as `''` for "whatever the repository defaults to". */
export interface GitImportConfig {
  url: string;
  ref?: string;
  path?: string;
}

/** What one import did, by frontmatter name. A re-import of the same repo shows
 *  up under `updated` — the server upserts, so it lands as new versions rather
 *  than duplicate skills. */
export interface SkillImportResult {
  created: string[];
  updated: string[];
  items: Skill[];
}

/**
 * `credentialId` binds a stored `basic_auth` credential to every skill this
 * import creates, so the repository can be a private one and later update checks
 * can authenticate too. It travels beside `config`, not inside it: the server
 * resolves the id and injects the *secret* into the source config itself, and a
 * `credential` the client supplied would be believed if it arrived that way.
 *
 * Omitted entirely when there is none, rather than sent as `''` — a public
 * import must put exactly the bytes on the wire it always has.
 */
export const importSkillsFromSource = (
  source: string,
  config: Record<string, string>,
  credentialId?: string,
) =>
  api<SkillImportResult>('/api/skills/import-source', {
    method: 'POST',
    body: credentialId ? { source, config, credential_id: credentialId } : { source, config },
  });

/* -- draft generation -------------------------------------------------- */

export interface SkillGenerateBody {
  prompt: string;
  /** A workspace model profile by name; omitted = the workspace default. */
  model_profile?: string;
}

export interface SkillGenerateResult {
  skill_markdown: string;
  model_used: string;
  /** `builtin` (one model call) or `flow` (the configured generator pipeline). */
  source: string;
}

export interface RefineTurn {
  role: 'user' | 'assistant';
  content: string;
}

/**
 * How many transcript **entries** `/api/skills/refine` accepts — a Pydantic
 * `max_length` (`MAX_TRANSCRIPT_TURNS` in `skillgen_gateway.py`), so one more
 * than this is a 422 for the whole request, not a truncation.
 *
 * Entries, not turns: a turn is a user line plus an assistant line, so this is
 * ten turns' worth. The client sends the most recent entries and drops the
 * oldest — a long conversation loses its beginning rather than breaking.
 * **Must match the server constant.**
 */
export const MAX_TRANSCRIPT_ENTRIES = 20;

/** The last `MAX_TRANSCRIPT_ENTRIES` entries, oldest dropped first. */
export const trimTranscript = (transcript: RefineTurn[]): RefineTurn[] =>
  transcript.length <= MAX_TRANSCRIPT_ENTRIES
    ? transcript
    : transcript.slice(transcript.length - MAX_TRANSCRIPT_ENTRIES);

export interface SkillRefineBody {
  current_markdown: string;
  instruction: string;
  transcript: RefineTurn[];
}

export interface SkillRefineResult {
  skill_markdown: string;
  reply: string;
}

/** Drafts only — this writes nothing. The draft becomes a skill through
 *  `createSkill`/`updateSkill`, and scans there like anything else. */
export const generateSkill = (body: SkillGenerateBody) =>
  api<SkillGenerateResult>('/api/skills/generate', { method: 'POST', body });

/** Stateless: the transcript is held by the caller, never by the server. */
export const refineSkill = (body: SkillRefineBody) =>
  api<SkillRefineResult>('/api/skills/refine', { method: 'POST', body });

/* -- upstream updates -------------------------------------------------- */

export interface UpstreamCheck {
  state: UpstreamState;
  imported_commit_sha: string | null;
  upstream_commit_sha: string | null;
  checked_at: string | null;
  /** True when the stored answer came back without a network call (24h TTL). */
  throttled: boolean;
}

export interface SkillUpdatePreview {
  current_md: string;
  upstream_md: string;
  upstream_commit: string | null;
  unchanged: boolean;
}

export interface SkillUpdateImport {
  skill: Skill;
  /** False when upstream held the same bytes — no version was created. */
  updated: boolean;
}

/** Has the repository moved? Throttled server-side to once a day unless
 *  `force`, which is what makes the page-load sweep affordable. */
export const checkSkillUpstream = (id: string, force = false) =>
  api<UpstreamCheck>(`/api/skills/${id}/check-upstream`, { method: 'POST', body: { force } });

export const previewSkillUpdate = (id: string) =>
  api<SkillUpdatePreview>(`/api/skills/${id}/preview-update`, { method: 'POST' });

export const importSkillUpdate = (id: string) =>
  api<SkillUpdateImport>(`/api/skills/${id}/import-update`, { method: 'POST' });

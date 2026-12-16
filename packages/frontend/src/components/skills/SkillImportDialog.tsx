/**
 * Import skills from outside Tamtree — the *only* external intake.
 *
 * Three ways in, one landing: a repository, a `.md` file off the disk, or text
 * pasted from wherever the user found it. Every one of them ends in the same
 * place — a skill in `Checking…` with its provenance recorded — because they all
 * go through the endpoints that run the scan funnel. Nothing here can put
 * content in front of an agent; only a clean scan can.
 *
 * There is deliberately no marketplace tab. Every listing on the
 * aggregator sites resolves to a GitHub repository, which the Git tab already
 * imports, and a first-class registry tab would put an unvetted namespace inside
 * the trust path for no capability gain. The hint under the URL field says that
 * in the one place it matters: to someone who has a marketplace page open.
 *
 * `origin` is what the server records as provenance, and it is *the client's
 * claim about itself* — `git` and `template` are refused here (the server 422s),
 * so a paste can never wear a "from Git" trust cue.
 *
 * A private repository is authenticated by picking a stored credential, never by
 * writing one into the URL. The `token@host` form is refused here as well as at
 * the server, because saying it before the round trip is the difference between
 * a correction and a rejection — and because that URL is how everyone writes
 * their first private import.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileUp, GitBranch, ShieldCheck } from 'lucide-react';
import { useRef, useState } from 'react';
import { Link } from 'react-router';

import { Button, Input, Label, Modal, Notice, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Tabs, TabsContent, TabsList, TabsTrigger } from '../ui';
import { listCredentials } from '../../lib/api/credentials';
import {
  createSkill,
  importSkillsFromSource,
  type SkillImportResult,
} from '../../lib/api/skills';

type ImportTab = 'git' | 'upload' | 'paste';

/** One row of the per-file result list. Uploads are N independent creates, so a
 *  bad file has to fail on its own line rather than taking the batch down —
 *  unlike a git import, which is fail-closed for the whole repository. */
export interface FileOutcome {
  file: string;
  ok: boolean;
  message: string;
}

/** Two files picked from different folders can share a basename, and `file`
 *  is what the row shows — so the list is keyed on the picker's own ordering
 *  instead, which is unique whatever the names are. */
function outcomeKey(outcome: FileOutcome, index: number): string {
  return `${index}:${outcome.file}`;
}

const TABS: { key: ImportTab; label: string }[] = [
  { key: 'git', label: 'From Git' },
  { key: 'upload', label: 'Upload files' },
  { key: 'paste', label: 'Paste' },
];

const MAX_UPLOAD_FILES = 20;

/** Git over https *is* HTTP basic auth, so this is the one credential type that
 *  can authenticate a repository. Filtering rather than listing everything keeps
 *  a user from picking an OAuth2 or bearer credential and getting a 401 from the
 *  remote as their explanation. */
const GIT_CREDENTIAL_TYPE = 'basic_auth';

/** Radix forbids an empty `SelectItem` value, so "public repository" needs a
 *  name of its own. Never sent — it maps back to no credential at submit. */
const NO_CREDENTIAL = 'none';

function errorMessage(cause: unknown): string {
  return cause instanceof Error ? cause.message : 'Something went wrong.';
}

/** Mirrors `tamtree_kernel.git_auth.url_carries_userinfo`: only the *authority* is
 *  inspected, so `?ref=v1@2` is an ordinary URL and `https://tok@github.com/x`
 *  is not. Unparseable URLs are left to the https check to reject. */
function urlCarriesUserinfo(raw: string): boolean {
  try {
    const parsed = new URL(raw);
    return parsed.username !== '' || parsed.password !== '';
  } catch {
    return false;
  }
}

/** Why this URL cannot be imported, or `null` if it can. Both cases end at the
 *  same server refusal; the difference is that only one of them has a fix the
 *  user can see, so the messages are not shared. */
function urlProblem(raw: string): string | null {
  const url = raw.trim();
  if (url === '') return null;
  if (!url.startsWith('https://')) return 'Only https:// repository URLs can be imported.';
  if (urlCarriesUserinfo(url)) {
    return 'Remove the username or token before the “@” — pick a stored credential below instead, so the secret never travels in the URL.';
  }
  return null;
}

/** "Imported 3 skills — they're being safety-checked now." */
export function importedSummary(result: SkillImportResult): string {
  const total = result.created.length + result.updated.length;
  const noun = total === 1 ? 'skill' : 'skills';
  return `Imported ${total} ${noun} — they’re being safety-checked now.`;
}

export function SkillImportDialog({
  isOpen,
  onClose,
}: {
  isOpen: boolean;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<ImportTab>('git');

  const [url, setUrl] = useState('');
  const [ref, setRef] = useState('');
  const [path, setPath] = useState('');
  //: `''` = public repository, which is what almost every import is.
  const [credentialId, setCredentialId] = useState('');
  const [pasted, setPasted] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  //: How many the picker dropped to reach `MAX_UPLOAD_FILES`. Silently keeping
  //: the first 20 of 30 is the worst version of this: the import reports
  //: success and ten files were never read.
  const [dropped, setDropped] = useState(0);
  const fileRef = useRef<HTMLInputElement>(null);

  const [result, setResult] = useState<SkillImportResult | null>(null);
  const [outcomes, setOutcomes] = useState<FileOutcome[]>([]);

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['skills'] });

  // Only while the dialog is open: the skills listing renders this component
  // closed, and a credential list is not something to fetch on every page view.
  const credentials = useQuery({
    queryKey: ['credentials'],
    queryFn: listCredentials,
    enabled: isOpen,
  });
  const gitCredentials = (credentials.data?.items ?? []).filter(
    (entry) => entry.type === GIT_CREDENTIAL_TYPE,
  );

  const gitImport = useMutation({
    mutationFn: () =>
      importSkillsFromSource(
        'git',
        { url: url.trim(), ref: ref.trim(), path: path.trim() },
        credentialId || undefined,
      ),
    onSuccess: (imported) => {
      setResult(imported);
      invalidate();
    },
  });

  const pasteImport = useMutation({
    mutationFn: () => createSkill({ content_md: pasted, origin: 'paste' }),
    onSuccess: (skill) => {
      setResult({ created: [skill.name], updated: [], items: [skill] });
      setPasted('');
      invalidate();
    },
  });

  /* One create per file, each awaited in turn: the server upserts by
     frontmatter name, so two files naming the same skill must land as two
     versions in a defined order rather than racing for `MAX(version)+1`. */
  const uploadImport = useMutation({
    mutationFn: async () => {
      const rows: FileOutcome[] = [];
      for (const file of files) {
        try {
          const skill = await createSkill({ content_md: await file.text(), origin: 'upload' });
          rows.push({ file: file.name, ok: true, message: `Imported as “${skill.name}”` });
        } catch (cause) {
          rows.push({ file: file.name, ok: false, message: errorMessage(cause) });
        }
      }
      return rows;
    },
    onSuccess: (rows) => {
      setOutcomes(rows);
      setFiles([]);
      setDropped(0);
      if (fileRef.current) fileRef.current.value = '';
      if (rows.some((row) => row.ok)) invalidate();
    },
  });

  const reset = () => {
    setResult(null);
    setOutcomes([]);
    gitImport.reset();
    pasteImport.reset();
    uploadImport.reset();
  };

  const close = () => {
    reset();
    setUrl('');
    setRef('');
    setPath('');
    setCredentialId('');
    setPasted('');
    setFiles([]);
    setDropped(0);
    onClose();
  };

  const urlWrong = urlProblem(url);
  const busy = gitImport.isPending || pasteImport.isPending || uploadImport.isPending;

  const action: { label: string; disabled: boolean; run: () => void } =
    tab === 'git'
      ? {
          label: 'Import from Git',
          disabled: url.trim() === '' || urlWrong !== null,
          run: () => {
            reset();
            gitImport.mutate();
          },
        }
      : tab === 'upload'
        ? {
            label: files.length > 1 ? `Import ${files.length} files` : 'Import file',
            disabled: files.length === 0,
            run: () => {
              reset();
              uploadImport.mutate();
            },
          }
        : {
            label: 'Import skill',
            disabled: pasted.trim() === '',
            run: () => {
              reset();
              pasteImport.mutate();
            },
          };

  const failure =
    gitImport.error ?? pasteImport.error ?? (uploadImport.error as Error | null) ?? null;

  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      title="Import skills"
      description="Bring in a SKILL.md written somewhere else — a repository, a file, or text you paste."
      maxWidth={620}
      footer={
        <>
          <Button variant="ghost" onClick={close}>
            Close
          </Button>
          <Button disabled={action.disabled || busy} loading={busy} onClick={action.run}>
            {action.label}
          </Button>
        </>
      }
    >
      <Notice tone="info" icon={ShieldCheck} title="Imported skills are quarantined until checked">
        Anything you bring in is scanned for leaked passwords, hidden instructions and prompt tricks
        before any agent can attach it.
      </Notice>

      <Tabs
        className="mt-5"
        value={tab}
        onValueChange={(value) => {
          setTab(value as ImportTab);
          reset();
        }}
      >
        <TabsList aria-label="Where to import from" variant="underline">
          {TABS.map((entry) => (
            <TabsTrigger key={entry.key} value={entry.key}>
              {entry.label}
            </TabsTrigger>
          ))}
        </TabsList>

        <TabsContent value="git">
          <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-url">Repository URL</Label>
              <Input
                id="import-url"
                placeholder="https://github.com/blader/humanizer"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
              />
              {urlWrong ? (
                <p className="text-sm text-danger-ink">{urlWrong}</p>
              ) : (
                <p className="text-sm text-ink-3">
                  Marketplace pages usually point at a GitHub repository — paste that repository’s
                  URL.
                </p>
              )}
            </div>
            <div className="grid grid-cols-2 gap-4">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="import-ref">Branch or tag</Label>
                <Input
                  id="import-ref"
                  placeholder="Default branch"
                  value={ref}
                  onChange={(event) => setRef(event.target.value)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="import-path">Folder</Label>
                <Input
                  id="import-path"
                  placeholder="Whole repository"
                  value={path}
                  onChange={(event) => setPath(event.target.value)}
                />
              </div>
            </div>
            <div className="flex flex-col gap-1.5">
              {gitCredentials.length === 0 ? (
                <>
                  <Label>Credential</Label>
                  <p className="text-sm text-ink-3">
                    Public repositories need none. To import a private one, save a{' '}
                    <span className="font-semibold text-ink-2">Basic auth</span> credential under{' '}
                    <Link to="/credentials" className="font-semibold text-brand-ink hover:underline">
                      Credentials
                    </Link>{' '}
                    — an access token goes in the password field — then come back.
                  </p>
                </>
              ) : (
                <>
                  <Label htmlFor="import-credential">Credential</Label>
                  <Select
                    value={credentialId || NO_CREDENTIAL}
                    onValueChange={(value) => setCredentialId(value === NO_CREDENTIAL ? '' : value)}
                  >
                    <SelectTrigger id="import-credential" aria-label="Credential">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={NO_CREDENTIAL}>None — public repository</SelectItem>
                      {gitCredentials.map((entry) => (
                        <SelectItem key={entry.id} value={entry.id}>
                          {entry.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-sm text-ink-3">
                    Only needed for a private repository. It stays bound to the skills this import
                    creates, so update checks can authenticate too.
                  </p>
                </>
              )}
            </div>
            <p className="flex items-start gap-2 text-sm text-ink-3">
              <GitBranch size={14} aria-hidden className="mt-0.5 shrink-0" />
              Tamtree looks for a <code className="font-mono">SKILL.md</code> in each folder, and
              falls back to every <code className="font-mono">.md</code> file it finds.
            </p>
          </div>
        </TabsContent>

        <TabsContent value="upload">
          <div className="flex flex-col gap-3">
            <Label htmlFor="import-files">Markdown files</Label>
            <input
              ref={fileRef}
              id="import-files"
              type="file"
              accept=".md,text/markdown"
              multiple
              onChange={(event) => {
                const picked = Array.from(event.target.files ?? []);
                setFiles(picked.slice(0, MAX_UPLOAD_FILES));
                setDropped(Math.max(0, picked.length - MAX_UPLOAD_FILES));
              }}
              className="text-sm text-ink-2 file:mr-3 file:rounded-btn file:border file:border-line-2 file:bg-surface file:px-3 file:py-1.5 file:text-sm file:font-semibold file:text-ink-2"
            />
            {dropped > 0 && (
              <Notice
                tone="warn"
                title={`Only the first ${MAX_UPLOAD_FILES} of your ${dropped + MAX_UPLOAD_FILES} files will be imported`}
              >
                {MAX_UPLOAD_FILES} files at a time is the limit. Bring the other {dropped} over in a
                second batch.
              </Notice>
            )}
            <p className="flex items-start gap-2 text-sm text-ink-3">
              <FileUp size={14} aria-hidden className="mt-0.5 shrink-0" />
              Each file must start with a <code className="font-mono">---</code> block naming the
              skill. Files are imported one at a time, so one bad file doesn’t stop the rest.
            </p>
          </div>
        </TabsContent>

        <TabsContent value="paste">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="import-paste">SKILL.md</Label>
            <textarea
              id="import-paste"
              rows={12}
              spellCheck={false}
              value={pasted}
              onChange={(event) => setPasted(event.target.value)}
              placeholder={'---\nname: refund-policy\ndescription: When a customer asks for a refund.\n---\n\nWhat the agent should do…'}
              className="w-full rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] font-mono text-sm leading-relaxed text-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
            />
          </div>
        </TabsContent>
      </Tabs>

      {failure && (
        <Notice className="mt-4" tone="error" title="That import didn’t work">
          {errorMessage(failure)}
        </Notice>
      )}

      {result && (
        <Notice className="mt-4" tone="success" title={importedSummary(result)}>
          {result.created.length > 0 && <p>New: {result.created.join(', ')}</p>}
          {result.updated.length > 0 && (
            <p>Updated as a new version: {result.updated.join(', ')}</p>
          )}
        </Notice>
      )}

      {outcomes.length > 0 && (
        <ul className="mt-4 flex flex-col gap-1.5">
          {outcomes.map((outcome, index) => (
            <li
              key={outcomeKey(outcome, index)}
              className="flex items-baseline gap-2 rounded-btn border border-line bg-surface-2 px-3 py-2 text-sm"
            >
              <span aria-hidden className={outcome.ok ? 'text-good-ink' : 'text-danger-ink'}>
                {outcome.ok ? '✓' : '✕'}
              </span>
              <span className="font-mono text-ink-2">{outcome.file}</span>
              <span className={outcome.ok ? 'text-ink-3' : 'text-danger-ink'}>
                {outcome.message}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

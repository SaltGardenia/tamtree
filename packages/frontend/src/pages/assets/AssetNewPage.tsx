/**
 * /assets/new — uploading into the asset library, on its own page.
 *
 * It was a bordered box that unfolded between the listing's hero and its filter
 * bar, pushing the grid you were adding to down the page, behind a primary that
 * read "Close" while it was open. A drop target that competes for the same
 * scroll as a grid of thumbnails is also the one place a stray drop lands on
 * the wrong thing.
 *
 * **This is the create page that is not one-form-one-record.** It makes as many
 * assets as you give it files, so the hero primary counts them ("Upload 3") and
 * the rail reports the upload rather than describing a single file that does
 * not exist yet — see `AssetRailEmpty`.
 *
 * Viewers never get here: the listing does not offer the primary, and the page
 * says so plainly rather than rendering a drop target that would 403
 * (the UI never offers an action the authz matrix would reject).
 */

import { useQueryClient } from '@tanstack/react-query';
import { Images } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  Field,
  Input,
  PageHeader,
  Section,
  useToast,
} from '../../components/ui';
import { Dropzone, type StagedFile } from '../../components/upload/Dropzone';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { useSession, useCan } from '../../lib/session';
import { uploadAsset } from '../../lib/api/assets';
import { AssetRailEmpty } from './AssetRail';

/** What the upload copy has always promised. Enforced by the dropzone since
 *   rather than only being written on the label. */
const MAX_ASSET_BYTES = 500 * 1024 * 1024;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Something went wrong.';
}

export function AssetNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const session = useSession();
  const canWrite = useCan('write:assets');

  const [staged, setStaged] = useState<StagedFile[]>([]);
  const [tags, setTags] = useState('');
  const [busy, setBusy] = useState(false);

  const pending = staged.filter((entry) => entry.status === 'pending').length;
  const uploaded = staged.filter((entry) => entry.status === 'done').length;
  const failed = staged.filter((entry) => entry.status === 'error').length;

  const uploadAll = async () => {
    setBusy(true);
    let landed = 0;
    let broke = 0;
    for (let i = 0; i < staged.length; i += 1) {
      // `error` covers a file the dropzone refused before it was ever read, as
      // well as one whose upload failed — neither should be retried in this
      // loop, and `done` is already stored.
      if (staged[i].status !== 'pending') continue;
      setStaged((prev) => prev.map((s, idx) => (idx === i ? { ...s, status: 'uploading' } : s)));
      try {
        await uploadAsset(staged[i].file, { tags: tags.trim() || undefined });
        landed += 1;
        setStaged((prev) => prev.map((s, idx) => (idx === i ? { ...s, status: 'done' } : s)));
      } catch (error) {
        broke += 1;
        setStaged((prev) =>
          prev.map((s, idx) =>
            idx === i ? { ...s, status: 'error', error: errorMessage(error) } : s,
          ),
        );
      }
    }
    setBusy(false);
    await queryClient.invalidateQueries({ queryKey: ['assets'] });

    /* Counted in the loop rather than read back off state: the tally is what
       just happened in this batch, and it is reported once. A toast per file
       buries the one that failed under the nine that did not — the per-file
       message stays on its own row in the dropzone regardless. */
    if (broke > 0) {
      toast(`Uploaded ${landed}; ${broke} couldn’t be added.`, 'error');
    } else if (landed > 0) {
      toast(`Uploaded ${landed} file${landed === 1 ? '' : 's'}.`, 'success');
    }
  };

  /* Files chosen and not yet sent are work. Ones that already landed are not —
     they are in the library whether you stay on this page or not. */
  const dirty = pending > 0;
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'Upload Assets', icon: Images, back: '/assets' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Leave without uploading the files you chose?')) {
          event.preventDefault();
        }
      }
    : null;
  useLeaveGuard(guardLeave);

  if (session.data && !canWrite) {
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="You can’t upload to this workspace."
            detail="Viewers can browse and download assets, but not add them."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => navigate('/assets')}>
                Back to assets
              </Button>
            }
          />
        </div>
      </div>
    );
  }

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/assets', label: 'Assets', onClick: guardLeave ?? undefined }}
          title="Upload files"
          lede="Brand files, images, audio and video your workflows and agents can reach by reference."
          docs="user-guide/agents-and-ai/agents"
          actions={
            <>
              {/* Only once something has landed: before that, Back is the way
                  out and a second exit beside it is noise. */}
              {uploaded > 0 && (
                <Button variant="secondary" onClick={() => navigate('/assets')}>
                  Done
                </Button>
              )}
              <Button disabled={pending === 0 || busy} onClick={() => void uploadAll()}>
                {busy ? 'Uploading…' : `Upload ${pending || ''}`.trim()}
              </Button>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Images}
              title="Files"
              description="Drop them in or choose them. The kind — image, video, audio, font — is detected from each file, so there is nothing to categorise by hand."
            >
              <div className="flex flex-col gap-4 p-5">
                <Dropzone
                  staged={staged}
                  onAdd={(next) => setStaged((prev) => [...prev, ...next])}
                  maxBytes={MAX_ASSET_BYTES}
                  hint="Up to 500 MB per file. Kind is detected for you."
                  label="Choose files to upload"
                  disabled={busy}
                />

                <Field
                  htmlFor="upload-tags"
                  label="Tags for these files"
                  hint="Comma-separated, and applied to every file in this batch. You can change them per asset afterwards."
                >
                  {(field) => (
                    <Input
                      {...field}
                      placeholder="e.g. brand, 2026-campaign"
                      value={tags}
                      onChange={(event) => setTags(event.target.value)}
                    />
                  )}
                </Field>
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <AssetRailEmpty staged={staged.length} uploaded={uploaded} failed={failed} />
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * The shared file dropzone — drag-drop or click-to-choose, with a staged
 * list that shows each file's fate.
 *
 * Extracted from `AssetsPage`'s local `UploadPanel`, which was the only one in
 * the app until the create-knowledge-base wizard needed the same affordance.
 * Two copies of "drag a file here" is how the two come to disagree about what
 * happens to an oversize one.
 *
 * **The staging list is the caller's state, and the upload loop is the caller's
 * too.** Assets upload to `/api/assets` with tags; knowledge documents post to a
 * knowledge base and then get ingested. Those are genuinely different jobs, and
 * a component that tried to own both would end up with a `kind` prop switching
 * between two unrelated code paths. What is shared is the *interaction* — a
 * target you can drop on, a list you can read — so that is all this owns.
 *
 * Rejection is visible, never silent (the spirit: "we didn't take that" has
 * to render as something). A file over the cap or outside the accept filter is
 * staged with an `error` status and its reason, rather than being dropped on the
 * floor — someone who drags twelve files and sees ten needs to know which two
 * did not make it and why.
 */

import { useRef, useState } from 'react';

import { formatBytes } from '../../lib/api/assets';
import { cn } from '../../lib/ui/utils';

export type StagedStatus = 'pending' | 'uploading' | 'done' | 'error';

export interface StagedFile {
  file: File;
  status: StagedStatus;
  error?: string;
}

/**
 * Whether a file clears this dropzone's `accept` filter.
 *
 * Extension-first, mime second, because a browser's mime guess for a `.md` file
 * is routinely `''` or `text/plain` while the extension is the thing the user
 * actually chose. Exported for its own unit test — the failure mode here is a
 * dropzone that silently refuses a file the pipeline can read perfectly well.
 */
export function acceptsFile(file: File, accept: string | undefined): boolean {
  if (!accept) return true;
  const patterns = accept
    .split(',')
    .map((entry) => entry.trim().toLowerCase())
    .filter(Boolean);
  if (patterns.length === 0) return true;
  const name = file.name.toLowerCase();
  const type = (file.type || '').toLowerCase();
  return patterns.some((pattern) => {
    if (pattern.startsWith('.')) return name.endsWith(pattern);
    if (pattern.endsWith('/*')) return type.startsWith(pattern.slice(0, -1));
    return type === pattern;
  });
}

/** Stage a batch, marking anything the filter or the cap refuses. Pure, so the
 *  rules are testable without a DOM and a drag event. */
export function stageFiles(
  files: File[],
  { accept, maxBytes }: { accept?: string; maxBytes?: number },
): StagedFile[] {
  return files.map((file) => {
    if (!acceptsFile(file, accept)) {
      return { file, status: 'error' as const, error: 'Not a supported file type' };
    }
    if (maxBytes !== undefined && file.size > maxBytes) {
      return { file, status: 'error' as const, error: `Over ${formatBytes(maxBytes)}` };
    }
    return { file, status: 'pending' as const };
  });
}

export function Dropzone({
  staged,
  onAdd,
  accept,
  maxBytes,
  hint,
  label = 'Choose files',
  disabled = false,
  className,
}: {
  staged: StagedFile[];
  onAdd: (files: StagedFile[]) => void;
  /** An `<input accept>` list — extensions and/or mime types, comma-separated. */
  accept?: string;
  maxBytes?: number;
  /** The line under the prompt. Say what is accepted, in the words a person
   *  would use, and only what is *actually* accepted —'s note on the
   *  copy that advertised Word documents nothing could parse. */
  hint?: string;
  /** Accessible name for the hidden file input. */
  label?: string;
  disabled?: boolean;
  className?: string;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  const add = (files: FileList | File[]) => {
    const next = stageFiles(Array.from(files), { accept, maxBytes });
    if (next.length > 0) onAdd(next);
  };

  return (
    <div className={className}>
      <div
        onDragOver={(event) => {
          if (disabled) return;
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          if (disabled) return;
          event.preventDefault();
          setDragging(false);
          add(event.dataTransfer.files);
        }}
        onClick={() => !disabled && inputRef.current?.click()}
        className={cn(
          'flex flex-col items-center justify-center rounded border border-dashed px-6 py-10 text-center',
          disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer',
          dragging ? 'border-brand bg-brand-soft/40' : 'border-line-2 bg-nested',
        )}
      >
        <p className="text-sm text-ink-2">Drag files here, or click to choose</p>
        {hint && <p className="mt-1 text-xs text-ink-3">{hint}</p>}
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={accept}
          className="hidden"
          aria-label={label}
          disabled={disabled}
          onChange={(event) => {
            if (event.target.files) add(event.target.files);
            // Cleared so choosing the same file twice in a row still fires a
            // change event — otherwise a retry after a failed upload does
            // nothing and looks like the button is broken.
            event.target.value = '';
          }}
        />
      </div>

      {staged.length > 0 && (
        <ul className="mt-4 flex flex-col gap-1.5">
          {staged.map((entry, index) => (
            <li
              key={`${entry.file.name}-${index}`}
              className="flex items-center justify-between gap-3 rounded border border-line-2 bg-nested px-3 py-2 text-sm"
            >
              <span className="truncate text-ink" title={entry.file.name}>
                {entry.file.name}
              </span>
              <span
                className={cn(
                  'shrink-0 text-xs',
                  entry.status === 'done' && 'text-good-ink',
                  entry.status === 'error' && 'text-danger-ink',
                  (entry.status === 'pending' || entry.status === 'uploading') && 'text-ink-3',
                )}
                title={entry.error}
              >
                {entry.status === 'done' && 'Uploaded'}
                {entry.status === 'uploading' && 'Uploading…'}
                {entry.status === 'pending' && formatBytes(entry.file.size)}
                {entry.status === 'error' && (entry.error ?? 'Failed')}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

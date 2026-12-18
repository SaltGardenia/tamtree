import type { PinnedItem } from '../../../editor/types';
import { formatBytes } from '../../../lib/api/assets';

/** One attachment as the run shows it: its name, type and size, and where its
 *  bytes are. A file a Cloud Function returned stays in the
 *  function's storage until a step reads it, so the chip names that place
 *  rather than implying Tamtree holds a copy. */
export interface AttachmentChip {
  item: number;
  name: string;
  mimeType: string;
  size: number;
  where: string;
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' ? (value as Record<string, unknown>) : null;
}

function whereFrom(ref: Record<string, unknown>): string {
  const source = record(ref.source);
  if (!source) return 'in Tamtree';
  if (source.kind === 's3') {
    return `in s3://${String(source.bucket ?? '')}/${String(source.key ?? '')} · copied when a step reads it`;
  }
  if (source.kind === 'url') {
    try {
      return `at ${new URL(String(source.url)).host} · copied when a step reads it`;
    } catch {
      return 'at a link · copied when a step reads it';
    }
  }
  return 'outside Tamtree';
}

/** The attachments on `items`, in item order, then by name. A link source
 *  shows its host only: the full link is often signed, and a chip is no
 *  place to put a credential on screen. */
export function attachmentChips(items: PinnedItem[]): AttachmentChip[] {
  const chips: AttachmentChip[] = [];
  items.forEach((item, index) => {
    const binary = record(item.binary);
    if (!binary) return;
    for (const name of Object.keys(binary).sort()) {
      const ref = record(binary[name]);
      if (!ref) continue;
      chips.push({
        item: index,
        name,
        mimeType: String(ref.mime_type ?? 'application/octet-stream'),
        size: typeof ref.size_bytes === 'number' ? ref.size_bytes : 0,
        where: whereFrom(ref),
      });
    }
  });
  return chips;
}

export function AttachmentChips({ items }: { items: PinnedItem[] }) {
  const chips = attachmentChips(items);
  if (chips.length === 0) return null;
  const many = items.length > 1;
  return (
    <ul aria-label="Attachments" className="flex flex-wrap gap-1.5">
      {chips.map((chip) => (
        <li
          key={`${chip.item}:${chip.name}`}
          className="rounded-btn border border-line bg-surface px-2 py-1 text-xs text-ink-2"
        >
          <span className="font-mono font-semibold text-ink">
            {many ? `${chip.item + 1} · ` : ''}
            {chip.name}
          </span>{' '}
          · {chip.mimeType}
          {chip.size > 0 ? ` · ${formatBytes(chip.size)}` : ''} · {chip.where}
        </li>
      ))}
    </ul>
  );
}

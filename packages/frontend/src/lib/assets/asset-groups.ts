/**
 * Derived facts for an output card — what a group of assets *is*, in words.
 *
 * `kind` is too coarse to describe a run's output: a subtitle track, a
 * transcript and a manifest are all `other`, which the grid used to show as
 * three cards reading "File". A file's role here comes from its MIME type and
 * extension, and is display-only — it never filters anything server-side.
 */

import type { Asset } from '../api/assets';

export type FileRole =
  | 'video'
  | 'audio'
  | 'image'
  | 'document'
  | 'subtitles'
  | 'text'
  | 'data'
  | 'font'
  | 'file';

/** Summary order on a card: the media people came for first, sidecars last. */
const ROLE_ORDER: FileRole[] = [
  'video',
  'audio',
  'image',
  'document',
  'subtitles',
  'text',
  'data',
  'font',
  'file',
];

const ROLE_LABEL: Record<FileRole, [singular: string, plural: string]> = {
  video: ['video', 'videos'],
  audio: ['audio file', 'audio files'],
  image: ['image', 'images'],
  document: ['document', 'documents'],
  subtitles: ['subtitle track', 'subtitle tracks'],
  text: ['text file', 'text files'],
  data: ['data file', 'data files'],
  font: ['font', 'fonts'],
  file: ['file', 'files'],
};

function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot === -1 ? '' : name.slice(dot + 1).toLowerCase();
}

export function fileRole(asset: Pick<Asset, 'name' | 'mime_type' | 'kind'>): FileRole {
  const mime = asset.mime_type.toLowerCase();
  const ext = extensionOf(asset.name);
  if (mime.startsWith('video/')) return 'video';
  if (mime.startsWith('audio/')) return 'audio';
  if (mime.startsWith('image/') || ['logo', 'banner'].includes(asset.kind)) return 'image';
  if (mime.includes('subrip') || mime === 'text/vtt' || ext === 'srt' || ext === 'vtt') {
    return 'subtitles';
  }
  if (mime === 'application/pdf' || ['doc', 'docx', 'odt', 'rtf'].includes(ext)) return 'document';
  if (mime.includes('json') || mime.includes('xml') || mime === 'text/csv' || ext === 'csv') {
    return 'data';
  }
  if (mime.startsWith('text/')) return 'text';
  if (asset.kind === 'font' || mime.startsWith('font/')) return 'font';
  return 'file';
}

/** The extension a type badge shows ("MP4", "SRT"), or null when there is none. */
export function fileBadge(name: string): string | null {
  const ext = extensionOf(name);
  return ext && ext.length <= 5 ? ext.toUpperCase() : null;
}

export interface ContentsEntry {
  role: FileRole;
  count: number;
  /** Pluralised for `count`, e.g. "subtitle tracks". */
  label: string;
}

/** What a group holds, one entry per role present, in `ROLE_ORDER`. Roles with
 *  no files are omitted rather than rendered as `0 videos`. */
export function contentsSummary(
  items: Pick<Asset, 'name' | 'mime_type' | 'kind'>[],
): ContentsEntry[] {
  const counts = new Map<FileRole, number>();
  for (const item of items) {
    const role = fileRole(item);
    counts.set(role, (counts.get(role) ?? 0) + 1);
  }
  return ROLE_ORDER.filter((role) => counts.has(role)).map((role) => {
    const count = counts.get(role) ?? 0;
    const [singular, plural] = ROLE_LABEL[role];
    return { role, count, label: count === 1 ? singular : plural };
  });
}

/** The file a group is mainly *about*: its first video, else audio, else image,
 *  else the first file. What the output page plays in its hero. */
export function primaryAsset<T extends Pick<Asset, 'name' | 'mime_type' | 'kind'>>(
  items: T[],
): T | undefined {
  for (const role of ['video', 'audio', 'image'] as const) {
    const match = items.find((item) => fileRole(item) === role);
    if (match) return match;
  }
  return items[0];
}

/** What the user calls an output — the same rule the server's `AssetGroup.title`
 *  applies, for a page that fetched the files rather than the group: one
 *  file is its own name; several are their shared name stem ("The Plant" for
 *  `The Plant.mp4`, `.srt`, …), else the workflow's name, else the first name. */
export function outputTitle(items: Pick<Asset, 'name'>[], flowName?: string | null): string {
  if (items.length === 0) return flowName ?? 'Output';
  if (items.length === 1) return items[0].name;
  const stems = items.map((item) => {
    const dot = item.name.lastIndexOf('.');
    return dot === -1 ? item.name : item.name.slice(0, dot);
  });
  let prefix = stems[0];
  for (const stem of stems.slice(1)) {
    while (!stem.startsWith(prefix)) prefix = prefix.slice(0, -1);
  }
  const trimmed = prefix.replace(/[ .\-_]+$/, '');
  return trimmed || flowName || items[0].name;
}

/** Text files small enough to open inline. A card shows a few lines of what
 *  the file says, which reads better than a grey glyph for a transcript or a
 *  manifest; anything past 64 KB is not worth fetching for six lines. */
export const TEXT_PREVIEW_MAX_BYTES = 64 * 1024;

export function isTextPreviewable(
  asset: Pick<Asset, 'name' | 'mime_type' | 'size_bytes'>,
): boolean {
  if (asset.size_bytes > TEXT_PREVIEW_MAX_BYTES) return false;
  const mime = asset.mime_type.toLowerCase();
  const ext = extensionOf(asset.name);
  return (
    mime.startsWith('text/') ||
    mime === 'application/json' ||
    ['srt', 'vtt', 'json', 'txt', 'md', 'csv'].includes(ext)
  );
}

/** The first `max` lines worth reading. Subtitles drop their cue numbers,
 *  timings and `WEBVTT` header, which are most of an `.srt`'s first lines and
 *  none of what it says. */
export function snippetLines(text: string, name: string, max = 6): string[] {
  const subtitles = ['srt', 'vtt'].includes(extensionOf(name));
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  const kept = subtitles
    ? lines.filter((line) => {
        const trimmed = line.trim();
        return trimmed !== '' && !/^\d+$/.test(trimmed) && !trimmed.includes('-->') && trimmed !== 'WEBVTT';
      })
    : lines;
  while (kept.length > 0 && kept[kept.length - 1].trim() === '') kept.pop();
  return kept.slice(0, max);
}


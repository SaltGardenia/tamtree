/**
 * An asset's own bytes, rendered inline — real media for image/audio/video, the
 * first lines of a small text file, a glyph tile for everything else.
 *
 * Lifted out of `AssetsPage` when the side panel became `/assets/:id`: the card
 * grid and the detail page both show the same asset, and a second copy of this
 * would have been the first thing to drift.
 *
 * Content rides the attachment endpoint. `<img>`/`<audio>`/`<video>`
 * ignore `Content-Disposition`, so they render inline where a navigation to the
 * same URL would download; a text snippet is a `fetch`, which does not care.
 *
 * A run's transcript, subtitles and manifest used to be three identical grey
 * glyphs. Now a card shows what the file says, and anything not shown as itself
 * carries its extension, so `SRT` and `JSON` are told apart at a glance.
 *
 * `variant`: `full` is a detail page's preview pane, `card` a grid tile, `icon`
 * a row's 40px thumbnail — media and a glyph only, the row carries its badge.
 */

import { useQuery } from '@tanstack/react-query';

import { fileBadge, isTextPreviewable, snippetLines } from '../../lib/assets/asset-groups';
import { assetContentUrl, type Asset } from '../../lib/api/assets';
import { Badge } from '../ui';

const KIND_GLYPH: Record<string, string> = {
  image: '🖼️',
  video: '🎬',
  audio: '🎵',
  font: '🔤',
  logo: '✳️',
  banner: '🏷️',
  other: '📄',
};

export type AssetPreviewVariant = 'full' | 'card' | 'icon';

export function AssetPreview({
  asset,
  variant = 'full',
}: {
  asset: Asset;
  variant?: AssetPreviewVariant;
}) {
  const src = assetContentUrl(asset.id);
  const textual = variant !== 'icon' && isTextPreviewable(asset);
  // An asset's bytes never change under its id, so one fetch serves every
  // card and page that shows it for the rest of the session.
  const text = useQuery({
    queryKey: ['asset-text', asset.id],
    queryFn: async () => {
      const response = await fetch(src, { credentials: 'same-origin' });
      if (!response.ok) throw new Error(`content ${response.status}`);
      return response.text();
    },
    enabled: textual,
    staleTime: Infinity,
    retry: false,
  });

  if (asset.mime_type.startsWith('image/')) {
    return (
      <img src={src} alt={asset.name} loading="lazy" className="h-full w-full object-cover" />
    );
  }
  if (asset.mime_type.startsWith('audio/') && variant !== 'icon') {
    return <audio controls src={src} className="w-full" />;
  }
  if (asset.mime_type.startsWith('video/') && variant === 'full') {
    return <video controls src={src} className="max-h-full max-w-full" />;
  }

  const badge = variant === 'icon' ? null : fileBadge(asset.name);
  const lines = textual && text.data !== undefined ? snippetLines(text.data, asset.name) : null;
  if (lines && lines.length > 0) {
    return (
      <div className="relative h-full w-full self-stretch">
        <pre
          data-testid="asset-snippet"
          className="h-full w-full overflow-hidden whitespace-pre-wrap break-words p-3 text-left font-mono text-xs leading-snug text-ink-2"
        >
          {/* Holds the badge's corner, so the first line wraps around it
              rather than running underneath. */}
          {badge && <span aria-hidden className="float-right ml-2 h-5 w-11" />}
          {lines.join('\n')}
        </pre>
        {badge && (
          <Badge tone="neutral" className="absolute right-2 top-2">
            {badge}
          </Badge>
        )}
      </div>
    );
  }
  return (
    <span className="flex flex-col items-center gap-1.5">
      <span className="text-2xl" aria-hidden>
        {KIND_GLYPH[asset.kind] ?? KIND_GLYPH.other}
      </span>
      {badge && <Badge tone="neutral">{badge}</Badge>}
    </span>
  );
}

/**
 * The rail beside an asset, and the shape `/assets/new` shows in its place.
 *
 * `/assets/new` is the one create page in this tree that is not "the detail
 * form before the record exists" — it makes *many* records from many files, not
 * one record from one form. So its rail mirrors the detail rail's widgets where
 * they map and reports the upload itself where they do not, rather than
 * pretending a single file is being described.
 *
 * The figures on the upload page are real counts of real files, which is what
 *  asks for: nothing measured is an empty state, and something measured is
 * never rounded into one.
 */

import { FileDigit, Hash, Upload } from 'lucide-react';
import { Link } from 'react-router';

import { Identifier, RailEmpty, RailStat, RailWidget, Timestamp } from '../../components/ui';
import { assetKindLabel, assetSourceLabel, formatBytes, type Asset } from '../../lib/api/assets';

export function AssetRail({ asset }: { asset: Asset }) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={FileDigit} label="File">
        <RailStat label="Kind" value={assetKindLabel(asset.kind)} />
        <RailStat
          label="Type"
          value={
            <span className="truncate font-mono text-xs" title={asset.mime_type}>
              {asset.mime_type}
            </span>
          }
        />
        <RailStat
          label="Size"
          value={<span className="tabular-nums">{formatBytes(asset.size_bytes)}</span>}
        />
        <RailStat label="Added" value={<Timestamp iso={asset.created_at} />} />
      </RailWidget>

      <RailWidget icon={Upload} label="Where it came from">
        <RailStat label="Source" value={assetSourceLabel(asset.source)} />
        {asset.created_by_run_id ? (
          <RailStat
            label="Run"
            value={
              <Link
                to={`/runs/${asset.created_by_run_id}`}
                className="text-brand-ink hover:underline"
              >
                Open the run →
              </Link>
            }
          />
        ) : (
          <RailEmpty>Uploaded by hand, not by a workflow</RailEmpty>
        )}
      </RailWidget>

      <RailWidget icon={Hash} label="Reference">
        {/* What a workflow step passes to reach these bytes. Read-only here —
            copying it is a hero action, because the rail holds no controls. */}
        <Identifier>{asset.id}</Identifier>
      </RailWidget>
    </div>
  );
}

export function AssetRailEmpty({
  staged,
  uploaded,
  failed,
}: {
  staged: number;
  uploaded: number;
  failed: number;
}) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={FileDigit} label="Selected">
        {staged === 0 ? (
          <RailEmpty>No files chosen yet</RailEmpty>
        ) : (
          <>
            <RailStat label="Files" value={<span className="tabular-nums">{staged}</span>} />
            <RailStat label="Uploaded" value={<span className="tabular-nums">{uploaded}</span>} />
            {failed > 0 && (
              <RailStat
                label="Failed"
                value={<span className="tabular-nums text-danger-ink">{failed}</span>}
              />
            )}
          </>
        )}
      </RailWidget>

      <RailWidget icon={Upload} label="Where it came from">
        {/* Knowable before anything lands: everything this page makes is an
            upload. A workflow's own output arrives through Save Asset. */}
        <RailStat label="Source" value="Uploaded" />
      </RailWidget>

      <RailWidget icon={Hash} label="Reference">
        <RailEmpty>Each file gets its own id once it lands</RailEmpty>
      </RailWidget>
    </div>
  );
}

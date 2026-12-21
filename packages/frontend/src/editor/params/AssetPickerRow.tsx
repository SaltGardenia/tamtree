import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../components/ui';
import { assetKindLabel, listAssets } from '../../lib/api/assets';
import type { ParamField } from '../types';
import { PanelField } from './PanelField';

/** Load Asset picker: the node's `asset_id` param renders as a dropdown
 *  of the workspace library — "use our logo in this flow" is a click, not an id
 *  paste. Same shape as the credential picker; the `name` field below stays for
 *  loading by name or an expression. */
export function AssetPickerRow({
  field,
  value,
  onChange,
}: {
  field: ParamField;
  value: unknown;
  onChange: (name: string, value: unknown) => void;
}) {
  const assets = useQuery({ queryKey: ['assets', { limit: 500 }], queryFn: () => listAssets({ limit: 500 }) });
  const items = assets.data?.items ?? [];
  const selectedId = value == null ? '' : String(value);

  return (
    <PanelField label={field.label} required={field.required}>
      <Select value={selectedId || undefined} onValueChange={(next) => onChange('asset_id', next)}>
        <SelectTrigger aria-label={field.label}>
          <SelectValue placeholder="Choose an asset" />
        </SelectTrigger>
        <SelectContent>
          {items.map((asset) => (
            <SelectItem key={asset.id} value={asset.id}>
              {asset.name} ({assetKindLabel(asset.kind)})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p className="text-sm text-ink-3">
        {items.length === 0 && 'Nothing in your library yet. '}
        <Link to="/assets" className="font-semibold text-brand-ink hover:underline">
          Open the Asset Library →
        </Link>
      </p>
    </PanelField>
  );
}

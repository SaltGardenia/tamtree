import { CLOUD_FUNCTION_CONNECTIONS } from '../../lib/api/cloud-functions';
import { RECORD_SOURCE_CONNECTIONS } from '../../lib/api/records';
import { WEBHOOK_TRIGGER_TYPES } from '../flow-lint';
import { CLOUD_FUNCTION_TYPE } from '../steppanel/cloud-call-confirm';
import type { NodeInstance, NodeManifest } from '../types';

/** Talks to the Sheets API itself, but with the Records nodes' Google connections. */
const GOOGLE_SHEETS_APPEND_TYPE = 'tamtree.google_sheets_append';

/** Which connection slots a step's panel lists, and which of them collapse
 *  into one Connection list (a Cloud Function's, a Google step's). Moved out
 *  of `ParamPanel` unchanged. `recordsSource` is set only on a Records step. */
export function credentialSlots(
  manifest: NodeManifest,
  instance: NodeInstance,
  recordsSource: string | null,
) {
  const values = instance.params;
  const isCloudFunction = manifest.name === CLOUD_FUNCTION_TYPE;
  const cloudProvider = typeof values.provider === 'string' ? values.provider : 'https';
  const cloudSlotTypes = CLOUD_FUNCTION_CONNECTIONS[cloudProvider] ?? [];
  // A Webhook trigger's signing secret only means something once "Verify
  // sender" checks one; a bound secret stays listed so it can be removed.
  const webhookUnverified =
    WEBHOOK_TRIGGER_TYPES.has(manifest.name) && (values.verify ?? 'none') === 'none';
  // sheet-records: a Google step takes a service account, the workspace's bot or
  // a Google account — the same one-Connection list as a Cloud Function, since
  // three stacked slots read as three things to fill in.
  const googleTypes =
    recordsSource !== null
      ? (RECORD_SOURCE_CONNECTIONS[recordsSource] ?? [])
      : manifest.name === GOOGLE_SHEETS_APPEND_TYPE
        ? (RECORD_SOURCE_CONNECTIONS.google_sheets ?? [])
        : [];
  const googleSlotTypes = googleTypes.filter((type) =>
    (manifest.credentials ?? []).some((requirement) => requirement.type === type),
  );
  const slots = (manifest.credentials ?? []).filter(
    (requirement) =>
      (!isCloudFunction || cloudSlotTypes.includes(requirement.type)) &&
      !(
        webhookUnverified &&
        requirement.type === 'webhook_secret' &&
        !instance.credentials[requirement.type]
      ),
  );
  return { cloudProvider, cloudSlotTypes, googleSlotTypes, slots };
}

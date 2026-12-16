/**
 * Cloud Functions — the two studio lookups behind the Cloud Function
 * step: the functions a connection can see, and what an AWS role connection
 * needs the customer to set up (for Cloud Functions, Bedrock models, or both).
 */
import { api } from './api';

export interface CloudFunctionOption {
  value: string;
  label: string;
  description: string;
}

export interface CloudFunctionPage {
  options: CloudFunctionOption[];
  next_cursor: string | null;
  /** A refusal from the provider (a missing permission, a region with no
   *  access). The picker says it and the free-text field stays usable. */
  error: string | null;
}

/** Which connection types each provider accepts, in the order the step
 *  prefers them. Mirrors each provider's `credential_types`; the panel uses it
 *  to show only the connection slots the chosen provider can use. */
export const CLOUD_FUNCTION_CONNECTIONS: Record<string, string[]> = {
  https: ['https_function'],
  aws_lambda: ['aws_role', 'aws_sigv4'],
};

/** The same types in the order the panel's one Connection list shows them:
 *  access keys first, the setup most AWS users already have. The step still
 *  prefers a role when an older step has both (`CLOUD_FUNCTION_CONNECTIONS`). */
export const CLOUD_FUNCTION_CONNECTION_MENU: Record<string, string[]> = {
  https: ['https_function'],
  aws_lambda: ['aws_sigv4', 'aws_role'],
};

export function listCloudFunctions(params: {
  credentialId: string;
  provider: string;
  region?: string | null;
  cursor?: string | null;
}): Promise<CloudFunctionPage> {
  const query = new URLSearchParams({
    credential_id: params.credentialId,
    provider: params.provider,
  });
  if (params.region) query.set('region', params.region);
  if (params.cursor) query.set('cursor', params.cursor);
  return api<CloudFunctionPage>(`/api/functions/list?${query.toString()}`);
}

/** A function's own answer to `describe`, in the contract dialect. A
 *  function that can't answer is a sentence in `error`, never a 4xx. */
export interface CloudFunctionDescription {
  input_schema: Record<string, unknown> | null;
  output_schema: Record<string, unknown> | null;
  error: string | null;
}

export function describeCloudFunction(params: {
  credentialId: string;
  provider: string;
  function: string;
  region?: string | null;
}): Promise<CloudFunctionDescription> {
  return api<CloudFunctionDescription>('/api/functions/describe', {
    method: 'POST',
    body: {
      credential_id: params.credentialId,
      provider: params.provider,
      function: params.function,
      region: params.region ?? null,
    },
  });
}

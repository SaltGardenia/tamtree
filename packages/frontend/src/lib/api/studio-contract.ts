/**
 * Hold the hand-written Studio API types to the
 * server's contract.
 *
 * `studio-api.gen.ts` is generated from the `/api` OpenAPI schema
 * (`make studio-types`; `make studio-types-check` fails when it is stale).
 * The types in `lib/` stay hand-written where they are more precise than the
 * schema (a `FlowDefinition` where the server says "object", a literal union
 * where it says "string"), but each one is checked against the generated
 * response type in a `*.contract.ts` file next to it. A field the server
 * renames, drops or retypes then fails `pnpm typecheck` instead of failing in
 * the browser.
 *
 * Usage, per type:
 *
 *   type _Flow = Conforms<StudioSchema<'StudioFlowOut'>, StudioFlow, 'definition'>;
 *   const _flow: _Flow = true;
 *
 * The third argument names fields the check skips because the frontend's type
 * is deliberately narrower. Each skip is a field the two sides are trusted to
 * agree on by hand; keep the list short and say why.
 */

import type { components, paths } from './studio-api.gen';

/** A named schema from the generated `/api` contract. */
export type StudioSchema<Name extends keyof components['schemas']> = components['schemas'][Name];

type JsonOf<R> = R extends { content: { 'application/json': infer T } } ? T : never;

/** The JSON body of an operation's 200 or 201 response. */
export type StudioResponse<P extends keyof paths, M extends keyof paths[P]> = paths[P][M] extends {
  responses: infer R;
}
  ? R extends { 200: infer Ok }
    ? JsonOf<Ok>
    : R extends { 201: infer Created }
      ? JsonOf<Created>
      : never
  : never;

/** A response as sent: every defaulted field present, at every depth. */
export type Sent<T> = T extends readonly (infer U)[]
  ? Sent<U>[]
  : T extends object
    ? { [K in keyof T]-?: Sent<Exclude<T[K], undefined>> }
    : T;

/**
 * The fields of `Client` that `Server` does not send with an accepted type.
 *
 * A Pydantic field with a default is optional in the schema (`?: T`), but a
 * response always carries it (no Studio route excludes unset or None fields),
 * so `undefined` is dropped from the server's side before comparing.
 */
export type MismatchedFields<Server, Client> = {
  [K in keyof Client]-?: K extends keyof Server
    ? [Sent<Exclude<Server[K], undefined>>] extends [Client[K]]
      ? never
      : K
    : undefined extends Client[K]
      ? never
      : K;
}[keyof Client];

/**
 * `true` when every field `Client` declares is one `Server` sends with a type
 * `Client` accepts, ignoring `Skip`. Otherwise an object naming the mismatched
 * fields, so `true satisfies Conforms<...>` fails to compile and says which.
 */
export type Conforms<Server, Client, Skip extends keyof Client = never> = [
  MismatchedFields<Server, Omit<Client, Skip>>,
] extends [never]
  ? true
  : { mismatched: MismatchedFields<Server, Omit<Client, Skip>> };

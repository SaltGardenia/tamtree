/**
 * "Generate from the trigger's schema" — a plausible
 * example payload from a JSON Schema, labelled *synthetic* where it is shown.
 * Deterministic (no randomness), so the same schema gives the same case.
 */

type Schema = {
  type?: string | string[];
  properties?: Record<string, Schema>;
  items?: Schema;
  enum?: unknown[];
  examples?: unknown[];
  default?: unknown;
  format?: string;
};

function firstType(schema: Schema): string | undefined {
  return Array.isArray(schema.type) ? schema.type.find((t) => t !== 'null') : schema.type;
}

function stringFor(name: string, format?: string): string {
  if (format === 'email' || /e-?mail/i.test(name)) return 'ada@example.com';
  if (format === 'date-time') return '2026-01-15T09:30:00Z';
  if (format === 'date') return '2026-01-15';
  if (format === 'uri' || /url|link/i.test(name)) return 'https://example.com';
  if (/name/i.test(name)) return 'Ada Lovelace';
  if (/id$/i.test(name)) return `${name.replace(/_?id$/i, '') || 'item'}-001`;
  return `example ${name}`.trim();
}

export function exampleFromSchema(schema: Schema, name = ''): unknown {
  if (schema.examples && schema.examples.length > 0) return schema.examples[0];
  if (schema.default !== undefined) return schema.default;
  if (schema.enum && schema.enum.length > 0) return schema.enum[0];
  switch (firstType(schema) ?? (schema.properties ? 'object' : undefined)) {
    case 'object':
      return Object.fromEntries(
        Object.entries(schema.properties ?? {}).map(([key, child]) => [
          key,
          exampleFromSchema(child, key),
        ]),
      );
    case 'array':
      return schema.items ? [exampleFromSchema(schema.items, name)] : [];
    case 'integer':
      return 42;
    case 'number':
      return 12.5;
    case 'boolean':
      return true;
    case 'null':
      return null;
    case 'string':
      return stringFor(name, schema.format);
    default:
      return null;
  }
}

/**
 * Edge-case inputs from one known-good payload — the cases
 * that break mappings in practice: an empty list, a field missing, a null, a
 * non-Latin string, a very long string. Deterministic, so the same payload
 * gives the same cases; saved labelled *synthetic*.
 */

export interface EdgeCase {
  name: string;
  payload: Record<string, unknown>;
}

const LONG = 'x'.repeat(10_000);
const UNICODE = 'Zoë 李雷 — ✓ “quotes” 🚀';

export function edgeCases(base: Record<string, unknown>, limit = 6): EdgeCase[] {
  const entries = Object.entries(base);
  const cases: EdgeCase[] = [];
  const array = entries.find(([, value]) => Array.isArray(value));
  if (array) cases.push({ name: `Empty ${array[0]}`, payload: { ...base, [array[0]]: [] } });
  const firstString = entries.find(([, value]) => typeof value === 'string');
  for (const [name] of entries.slice(0, 2)) {
    const { [name]: _dropped, ...rest } = base;
    void _dropped;
    cases.push({ name: `Missing ${name}`, payload: rest });
  }
  if (entries[0]) cases.push({ name: `Null ${entries[0][0]}`, payload: { ...base, [entries[0][0]]: null } });
  if (firstString) {
    cases.push({ name: `Unicode ${firstString[0]}`, payload: { ...base, [firstString[0]]: UNICODE } });
    cases.push({ name: `Very long ${firstString[0]}`, payload: { ...base, [firstString[0]]: LONG } });
  }
  if (entries.length === 0) cases.push({ name: 'Empty payload', payload: {} });
  return cases.slice(0, limit);
}

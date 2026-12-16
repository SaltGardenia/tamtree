/**
 * The mechanical half of vendor neutrality, for the frontend.
 *
 * import-linter's Rule 7 enforces this for Python and can say nothing about
 * `src/`, which is exactly where the violation had been living: a two-entry map
 * of store names in `lib/api/knowledge.ts`, so adding a vector store meant editing
 * the frontend. Every name the UI shows now comes from a manifest.
 *
 * **Comments are exempt on purpose.** `ExtensionConfigForm`'s docstring names
 * three stores to explain what it replaced, and losing that explanation to
 * satisfy a grep would be a bad trade — the rule is about what the code *does*,
 * not about never saying a vendor's name out loud.
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const SRC = dirname(dirname(fileURLToPath(import.meta.url)));

/** Names no core frontend file may *use*. Not exhaustive and not meant to be:
 *  it is a tripwire for the habit, not a blocklist of every vendor alive. */
const VENDORS = ['qdrant', 'pinecone', 'milvus', 'opensearch', 'weaviate', 'chroma'];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    if (!/\.tsx?$/.test(path) || /\.test\.tsx?$/.test(path)) return [];
    return [path];
  });
}

/** Source with block and line comments removed, so prose does not trip the rule. */
function withoutComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');
}

describe('vendor neutrality', () => {
  it('names no vector-store vendor in frontend code', () => {
    const offenders: string[] = [];
    for (const file of sourceFiles(SRC)) {
      const code = withoutComments(readFileSync(file, 'utf8')).toLowerCase();
      for (const vendor of VENDORS) {
        if (code.includes(vendor)) offenders.push(`${file.replace(SRC, '')}: ${vendor}`);
      }
    }
    expect(offenders).toEqual([]);
  });
});

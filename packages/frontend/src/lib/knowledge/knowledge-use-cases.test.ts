import { describe, expect, it } from 'vitest';

import type { Extension } from '../api/extensions';
import { USE_CASES, missingFor, presetFor, type Installed } from './knowledge-use-cases';

const ext = (family: string, name: string, useCases: string[] = []): Extension =>
  ({
    name,
    family,
    tier: 'code',
    declared: true,
    capabilities: null,
    plugin: 'p',
    enabled: true,
    manifest: { name, display_name: name, use_cases: useCases, params: [], credentials: [] },
  }) as unknown as Extension;

const card = (id: string) => USE_CASES.find((c) => c.id === id)!;

describe('knowledge use-case cards', () => {
  it('offers a card only when an installed plugin says it serves it', () => {
    const none: Installed = {};
    expect(missingFor(card('policies'), none).map((n) => n.label)).toEqual([
      'a layout-aware document parser',
    ]);
    const docling: Installed = { document_parsers: [ext('document_parsers', 'docling', ['policies'])] };
    expect(missingFor(card('policies'), docling)).toEqual([]);
    // A parser installed for something else does not count.
    const other: Installed = { document_parsers: [ext('document_parsers', 'ocr', ['scanned'])] };
    expect(missingFor(card('policies'), other)).toHaveLength(1);
  });

  it('presets the stages it found and the rewrites that are installed', () => {
    const installed: Installed = {
      document_parsers: [ext('document_parsers', 'docling', ['policies'])],
      chunk_enrichers: [ext('chunk_enrichers', 'contextual', ['policies'])],
      query_transforms: [ext('query_transforms', 'multi_query')],
    };
    const preset = presetFor(card('policies'), installed);
    expect(preset.pipeline.parser).toEqual({ name: 'docling', params: {} });
    expect(preset.pipeline.enrichers).toEqual([{ name: 'contextual', params: {} }]);
    // `condense` is the card's choice but is not installed here: skipped.
    expect(preset.query.transforms).toEqual([]);
    expect(preset.backing).toBe('vector_store');
  });

  it('points a provider card at its provider', () => {
    expect(presetFor(card('own_service'), {}).provider).toBe('http');
    const web: Installed = { knowledge_providers: [ext('knowledge_providers', 'websearch', ['news'])] };
    expect(presetFor(card('news'), web)).toMatchObject({ backing: 'provider', provider: 'websearch' });
  });
});

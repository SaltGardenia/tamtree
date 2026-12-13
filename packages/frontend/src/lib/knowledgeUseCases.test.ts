import { describe, expect, it } from 'vitest';

import type { Extension } from './extensions';
import { USE_CASES, improvementsFor, missingFor, presetFor, type Installed } from './knowledgeUseCases';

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

describe('knowledge use-case cards (knowledge-plugins F1)', () => {
  it('locks a card only on what it cannot work without, and an installed plugin must serve it', () => {
    const none: Installed = {};
    expect(missingFor(card('scanned'), none).map((n) => n.label)).toEqual([
      'an OCR or visual document parser',
    ]);
    const ocr: Installed = { document_parsers: [ext('document_parsers', 'ocr', ['scanned'])] };
    expect(missingFor(card('scanned'), ocr)).toEqual([]);
    // A parser installed for something else does not count.
    const other: Installed = { document_parsers: [ext('document_parsers', 'docling', ['policies'])] };
    expect(missingFor(card('scanned'), other)).toHaveLength(1);
  });

  it('offers what only makes a card better as an improvement, not a lock (journey review 5a)', () => {
    // An HR handbook's obvious fit used to need a layout parser.
    expect(missingFor(card('policies'), {})).toEqual([]);
    expect(improvementsFor(card('policies'), {}).map((n) => n.label)).toEqual([
      'a layout-aware document parser',
      'a contextual enricher',
    ]);
    const docling: Installed = { document_parsers: [ext('document_parsers', 'docling', ['policies'])] };
    expect(improvementsFor(card('policies'), docling).map((n) => n.label)).toEqual([
      'a contextual enricher',
    ]);
    expect(missingFor(card('reports'), {})).toEqual([]);
    expect(USE_CASES.map((c) => c.id)).not.toContain('general');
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

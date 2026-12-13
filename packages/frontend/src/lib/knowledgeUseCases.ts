/**
 * knowledge-plugins F1: the "What is this knowledge for?" cards
 * (research §2, use case → recommended pattern).
 *
 * A card is a preset: which stages to use and how to search. Plugins say
 * which cards they serve in their manifest's `use_cases`, so a card picks up,
 * say, a layout parser the moment one is installed, with no change here.
 *
 * Journey review (2026-12-13, decided 5a): a card is locked only by what it
 * genuinely cannot work without (`needs`): OCR for scans, a provider for a
 * provider-backed card. What only makes it better (`optional`) is offered as
 * an improvement, not a lock. "Policies and contracts", the obvious fit for an
 * HR handbook, used to need a layout parser, so a first knowledge base could not
 * start from it on a plain install, although the built-in parser reads one fine.
 */

import type { Extension, ExtensionFamily } from './extensions';
import {
  DEFAULT_PIPELINE,
  DEFAULT_QUERY_PIPELINE,
  type KnowledgePipeline,
  type KnowledgeQueryPipeline,
} from './knowledge';

export interface UseCaseNeed {
  family: ExtensionFamily;
  /** What to install, in plain words, when nothing installed serves it. */
  label: string;
}

export interface UseCase {
  id: string;
  title: string;
  description: string;
  /** Stages the card cannot work without; it is locked until they are installed. */
  needs: UseCaseNeed[];
  /** Stages that make it better: used when installed, offered as an
   *  improvement otherwise. */
  optional?: UseCaseNeed[];
  /** Where the knowledge lives: a provider owns it, or a vector store does. */
  backing: 'vector_store' | 'provider';
  /** Question rewrites to turn on, when installed. */
  transforms: string[];
  /** A fixed provider, for the cards that are about one (`http`). */
  provider?: string;
}

export const USE_CASES: UseCase[] = [
  {
    id: 'support',
    title: 'Customer support and FAQs',
    description: 'Help-centre articles and product docs. Follow-up questions are understood in context.',
    needs: [],
    backing: 'vector_store',
    transforms: ['condense'],
  },
  {
    id: 'policies',
    title: 'Policies and contracts',
    description: 'Contracts, HR policies and terms, read with their layout and tables.',
    needs: [],
    optional: [
      { family: 'document_parsers', label: 'a layout-aware document parser' },
      { family: 'chunk_enrichers', label: 'a contextual enricher' },
    ],
    backing: 'vector_store',
    transforms: ['condense'],
  },
  {
    id: 'reports',
    title: 'Reports and research',
    description: 'Long reports and board packs, with questions that span several of them.',
    needs: [],
    optional: [{ family: 'chunk_enrichers', label: 'a summarising enricher' }],
    backing: 'vector_store',
    transforms: ['decompose'],
  },
  {
    id: 'scanned',
    title: 'Scanned and visual documents',
    description: 'Scanned forms, slides and drawings, read with OCR or by their images.',
    needs: [{ family: 'document_parsers', label: 'an OCR or visual document parser' }],
    backing: 'vector_store',
    transforms: [],
  },
  {
    id: 'catalogue',
    title: 'Small catalogue or price list',
    description: 'A small set of facts that rarely changes. Small enough to send whole to the model.',
    needs: [],
    backing: 'vector_store',
    transforms: [],
  },
  {
    id: 'relationships',
    title: 'Relationships and compliance',
    description: 'Regulations, organisations and case files, searched through how things connect.',
    needs: [{ family: 'knowledge_providers', label: 'a graph knowledge provider' }],
    backing: 'provider',
    transforms: [],
  },
  {
    id: 'news',
    title: 'Market and news watch',
    description: 'Answers about the live web, from a search provider.',
    needs: [{ family: 'knowledge_providers', label: 'a web search provider' }],
    backing: 'provider',
    transforms: [],
  },
  {
    id: 'cloud_rag',
    title: 'Already on a cloud RAG service',
    description: 'Your Bedrock, Azure AI Search or Vertex knowledge base, searched where it is.',
    needs: [{ family: 'knowledge_providers', label: 'a managed RAG provider' }],
    backing: 'provider',
    transforms: [],
  },
  {
    id: 'own_service',
    title: 'Our own retrieval service',
    description: 'An in-house search service, reached over HTTP.',
    needs: [],
    backing: 'provider',
    provider: 'http',
    transforms: [],
  },
];

/** A draft saved before 5a may carry the retired "Something else" card. It set
 *  the defaults, which is what "Start from the defaults" does. */
export const RETIRED_DEFAULTS_CARD = 'general';

export type Installed = Partial<Record<ExtensionFamily, Extension[]>>;

/** The installed extension serving `card` in `family`, if any. */
export function servingExtension(
  card: UseCase,
  family: ExtensionFamily,
  installed: Installed,
): Extension | undefined {
  return (installed[family] ?? []).find(
    (extension) => extension.enabled && (extension.manifest.use_cases ?? []).includes(card.id),
  );
}

/** What is missing for `card`, as the needs not yet served. Empty: offered. */
export function missingFor(card: UseCase, installed: Installed): UseCaseNeed[] {
  return card.needs.filter((need) => !servingExtension(card, need.family, installed));
}

/** What would make `card` better and is not installed: offered as an
 *  improvement under the card, never as a lock. */
export function improvementsFor(card: UseCase, installed: Installed): UseCaseNeed[] {
  return (card.optional ?? []).filter((need) => !servingExtension(card, need.family, installed));
}

export interface UseCasePreset {
  pipeline: KnowledgePipeline;
  query: KnowledgeQueryPipeline;
  backing: 'vector_store' | 'provider';
  /** The provider the card picked, for a provider-backed card. */
  provider: string | null;
}

/** The card's stages, filled from what is installed. */
export function presetFor(card: UseCase, installed: Installed): UseCasePreset {
  const pick = (family: ExtensionFamily) => servingExtension(card, family, installed)?.name;
  const parser = pick('document_parsers');
  const enrichers = [...card.needs, ...(card.optional ?? [])]
    .filter((need) => need.family === 'chunk_enrichers')
    .map(() => pick('chunk_enrichers'))
    .filter((name): name is string => Boolean(name));
  const transforms = new Set((installed.query_transforms ?? []).map((t) => t.name));
  return {
    pipeline: {
      ...DEFAULT_PIPELINE,
      parser: parser ? { name: parser, params: {} } : null,
      enrichers: [...new Set(enrichers)].map((name) => ({ name, params: {} })),
    },
    query: {
      ...DEFAULT_QUERY_PIPELINE,
      transforms: card.transforms
        .filter((name) => transforms.has(name))
        .map((name) => ({ name, params: {} })),
    },
    backing: card.backing,
    provider: card.provider ?? pick('knowledge_providers') ?? null,
  };
}

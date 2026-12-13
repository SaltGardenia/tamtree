/**
 * /knowledge/new — create a knowledge base, one numbered step at a time.
 *
 * knowledge-plugins H3. Five steps, all on the page from the start so the whole
 * road is visible, each **locked until the one before it is finished**:
 *
 *   1. Name it            — a plain field the person fills in. Nothing guesses
 *                            it from the source any more: a name is how the base
 *                            is found later, so it is theirs to choose.
 *   2. What it's for      — the use-case cards; a card is a preset over steps 3
 *                            and 5, never a lock on them.
 *   3. Where it lives     — a store or a provider (ADR D1: nothing defaults it).
 *                            Before the content, because content needs a home,
 *                            and a provider that fills itself makes step 4
 *                            "not needed" rather than making it vanish.
 *   4. What's going in    — uploads go to **Assets › knowledge** first and must
 *                            be there before the step counts as done; they are
 *                            deleted 24 hours after upload.
 *   5. How to prepare it  — the pipeline, and the collapsed indexing settings.
 *
 * **It saves as you go.** Finishing step 1 creates the base as a *draft*
 * (`status: draft`), and the URL becomes `?draft=<id>` so the page can be left
 * and picked up again from the listing. A draft is listed and flagged, but
 * nothing can use it — agents cannot attach it, searches and workflow nodes
 * refuse it — until **Finish** publishes it and queues its documents. Indexing
 * starts then, not before, so the step-5 choices apply to it.
 *
 * The source tiles still render from the extension inventory: every external
 * source is a separate connectors subproject, and a hardcoded list would
 * advertise what a default install cannot serve. Upload and paste are intrinsic.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
  Compass,
  FileUp,
  Link2,
  Settings2,
  Tag,
  Type,
  Workflow,
  X,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';

import {
  Badge,
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  Disclosure,
  Field,
  Input,
  Notice,
  PageHeader,
  Textarea,
  useToast,
} from '../components/ui';
import {
  EmbeddingProfileSelect,
  WORKSPACE_DEFAULT,
} from '../components/knowledge/EmbeddingProfileSelect';
import { PipelineSettings, type PipelineDraft } from '../components/knowledge/PipelineSettings';
import {
  DEFAULT_SPLIT,
  SplitControls,
  splitErrors,
  type SplitValue,
} from '../components/knowledge/SplitControls';
import {
  NO_PROVIDER,
  ProviderPicker,
  providerConfigOf,
  type ProviderChoice,
} from '../components/knowledge/ProviderPicker';
import { StoreFitNotice } from '../components/knowledge/StoreFitNotice';
import { NewModelProfileDrawer } from '../components/create/NewModelProfileDrawer';
import { StoragePicker, type StorageChoice } from '../components/knowledge/StoragePicker';
import { WizardStep, type WizardStepState } from '../components/knowledge/WizardStep';
import { Dropzone, type StagedFile } from '../components/upload/Dropzone';
import { useLeaveGuard, usePageHeader } from '../layouts/AppShell';
import { ApiError } from '../lib/api';
import { formatBytes, getAsset, KNOWLEDGE_FOLDER, uploadAsset } from '../lib/assets';
import { listExtensions, type ExtensionFamily } from '../lib/extensions';
import {
  improvementsFor,
  missingFor,
  presetFor,
  RETIRED_DEFAULTS_CARD,
  USE_CASES,
  type Installed,
  type UseCase,
} from '../lib/knowledgeUseCases';
import { cn } from '../lib/utils';
import { builtinHead, listModelCollections } from '../lib/model-collections';
import {
  pasteMimeType,
  defaultPasteFilename,
  type DocumentCreate,
  type KnowledgeBase,
  type KnowledgeDraftState,
  createDocument,
  createKnowledgeBase,
  DEFAULT_PIPELINE,
  DEFAULT_QUERY_PIPELINE,
  getKnowledgeBase,
  pipelineOf,
  publishKnowledgeBase,
  queryPipelineOf,
  storedPipeline,
  storedQueryPipeline,
  updateKnowledgeBase,
} from '../lib/knowledge';
import { useDocumentUploadRules } from '../lib/useDocumentUploadRules';
import { listVectorStoreConnections } from '../lib/vectorStores';
import { KnowledgeIndexedWithEmpty } from './KnowledgeRail';

/** The two options that are not extensions, because they resolve no source. */
type IntrinsicKind = 'upload' | 'text';

interface Tile {
  kind: string;
  title: string;
  description: string;
  intrinsic?: IntrinsicKind;
}

const INTRINSIC_TILES: Tile[] = [
  {
    kind: 'upload',
    title: 'Upload files',
    description: 'PDFs, Markdown, text, spreadsheets — from this computer.',
    intrinsic: 'upload',
  },
  {
    kind: 'text',
    title: 'Paste text',
    description: 'Type or paste something in directly.',
    intrinsic: 'text',
  },
];

const INTRINSIC_KINDS = new Set(INTRINSIC_TILES.map((tile) => tile.kind));

/** Step 2's "none of these": done, with no preset applied. */
export const NO_USE_CASE = 'custom';
/** Step 4's "I'll add content later": done, with nothing to queue. */
export const CONTENT_LATER = 'later';

type DraftFile = NonNullable<KnowledgeDraftState['files']>[number];

const STEP_TITLES = [
  'Name it',
  'What is this knowledge for?',
  'Where should it live?',
  'What’s going in?',
  'How should we prepare it?',
] as const;

/** How long the page waits after the last change before saving the draft. */
const AUTOSAVE_MS = 700;

function isWebAddress(value: string): boolean {
  try {
    const parsed = new URL(value.trim());
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

/**
 * Which steps are finished, from what is on the page — never a counter the
 * page increments, so going back to change an earlier answer re-opens exactly
 * what that answer invalidates and nothing else.
 */
export function stepsDone(input: {
  saved: boolean;
  useCase: string | null;
  hasHome: boolean;
  takesDocuments: boolean;
  kind: string | null;
  intrinsic: boolean;
  files: number;
  uploading: boolean;
  text: string;
  url: string;
}): [boolean, boolean, boolean, boolean] {
  const content =
    !input.takesDocuments ||
    input.kind === CONTENT_LATER ||
    (input.kind === 'upload' && input.files > 0 && !input.uploading) ||
    (input.kind === 'text' && input.text.trim() !== '') ||
    ((input.kind === 'url' || input.kind === 'crawl') && isWebAddress(input.url)) ||
    (input.kind !== null &&
      !input.intrinsic &&
      input.kind !== 'url' &&
      input.kind !== 'crawl' &&
      input.kind !== 'upload' &&
      input.kind !== 'text');
  return [input.saved, input.useCase !== null, input.hasHome, content];
}

export function KnowledgeNewPage() {
  const uploadRules = useDocumentUploadRules();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { toast } = useToast();
  const [params, setParams] = useSearchParams();
  const draftParam = params.get('draft');

  const [kbId, setKbId] = useState<string | null>(draftParam);
  const [hydrated, setHydrated] = useState(draftParam === null);
  const [name, setName] = useState('');
  // 4.8: optional, saved with the name; agents read it to decide whether to search.
  const [description, setDescription] = useState('');
  const [savedDescription, setSavedDescription] = useState('');
  const [savedName, setSavedName] = useState('');
  const [nameError, setNameError] = useState<string | null>(null);
  const [kind, setKind] = useState<string | null>(null);
  const [url, setUrl] = useState('');
  const [text, setText] = useState('');
  const [files, setFiles] = useState<DraftFile[]>([]);
  const [staged, setStaged] = useState<StagedFile[]>([]);
  const [embedProfile, setEmbedProfile] = useState(WORKSPACE_DEFAULT);
  const [fit, setFit] = useState<boolean | null>(null);
  const [addingModel, setAddingModel] = useState(false);
  const [touchedEmbed, setTouchedEmbed] = useState(false);
  // ADR D1: no default store — the person connects one.
  const [storage, setStorage] = useState<StorageChoice>({
    vector_store: '',
    vector_store_connection_id: null,
  });
  const connections = useQuery({
    queryKey: ['vector-store-connections'],
    queryFn: listVectorStoreConnections,
  });
  const connectionName =
    connections.data?.items.find((row) => row.id === storage.vector_store_connection_id)?.name ??
    null;
  const [useCase, setUseCase] = useState<string | null>(null);
  const [backing, setBacking] = useState<'vector_store' | 'provider'>('vector_store');
  const [providerChoice, setProviderChoice] = useState<ProviderChoice>(NO_PROVIDER);
  const [pipelineDraft, setPipelineDraft] = useState<PipelineDraft>({
    pipeline: DEFAULT_PIPELINE,
    query: DEFAULT_QUERY_PIPELINE,
  });
  // Journey review 5b: piece size and overlap are set here, where they used
  // to be "tune it on the Settings tab once it is created". Saved with the
  // draft once in range; an out-of-range value says so under its field.
  const [split, setSplit] = useState<SplitValue>(DEFAULT_SPLIT);
  const splitValid = Object.keys(splitErrors(split)).length === 0;
  // 4.8: what a card (or the built-in defaults) last put in step 5, so
  // choosing another card can ask before replacing changes made there.
  const presetPipeline = useRef<PipelineDraft>({
    pipeline: DEFAULT_PIPELINE,
    query: DEFAULT_QUERY_PIPELINE,
  });
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');

  const sources = useQuery({
    queryKey: ['extensions', 'knowledge_sources'],
    queryFn: () => listExtensions('knowledge_sources'),
  });
  const family = (familyName: ExtensionFamily) => ({
    queryKey: ['extensions', familyName],
    queryFn: () => listExtensions(familyName),
  });
  const parsers = useQuery(family('document_parsers'));
  const enrichers = useQuery(family('chunk_enrichers'));
  const transforms = useQuery(family('query_transforms'));
  const providers = useQuery(family('knowledge_providers'));
  const installed: Installed = {
    document_parsers: parsers.data?.items ?? [],
    chunk_enrichers: enrichers.data?.items ?? [],
    query_transforms: transforms.data?.items ?? [],
    knowledge_providers: providers.data?.items ?? [],
  };
  const collections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
  });
  /* The Embedding collection's head — what this base would embed with if the
     field were left blank. Copied down at creation, not followed (D10): a
     collection's head is designed to move, and a base's vectors must not. */
  const embedHead = builtinHead(collections.data?.items, 'embedding');
  useEffect(() => {
    if (touchedEmbed || !embedHead || !hydrated) return;
    setEmbedProfile((current) => (current === WORKSPACE_DEFAULT ? embedHead.name : current));
  }, [touchedEmbed, embedHead, hydrated]);

  /* ---- resume a draft ------------------------------------------------------ */

  const existing = useQuery({
    queryKey: ['knowledge-base', draftParam],
    queryFn: () => getKnowledgeBase(draftParam as string),
    enabled: draftParam !== null && !hydrated,
  });
  useEffect(() => {
    const kb = existing.data;
    if (!kb || hydrated) return;
    if (kb.status !== 'draft') {
      // Finished elsewhere (another tab, a teammate): it has a page of its own.
      navigate(`/knowledge/${kb.id}`, { replace: true });
      return;
    }
    const state = kb.draft ?? {};
    setKbId(kb.id);
    setName(kb.name);
    setSavedName(kb.name);
    setDescription(kb.description ?? '');
    setSavedDescription(kb.description ?? '');
    setUseCase(state.use_case ?? null);
    if (kb.backing === 'provider') {
      setBacking('provider');
      const { credential_id: credential, ...config } = kb.provider_config ?? {};
      setProviderChoice({
        provider: kb.provider,
        config: {
          config: config as ProviderChoice['config']['config'],
          credentials: credential ? { credential: String(credential) } : {},
        },
      });
    } else if (kb.backing === 'vector_store') {
      setBacking('vector_store');
      setStorage({
        vector_store: kb.vector_store,
        vector_store_connection_id: kb.vector_store_connection_id ?? null,
      });
    }
    setKind(state.source_kind ?? null);
    setUrl(state.url ?? '');
    setText(state.text ?? '');
    setFiles(state.files ?? []);
    setPipelineDraft({ pipeline: pipelineOf(kb), query: queryPipelineOf(kb) });
    presetPipeline.current = { pipeline: pipelineOf(kb), query: queryPipelineOf(kb) };
    setSplit({
      chunk_strategy: kb.chunk_strategy as SplitValue['chunk_strategy'],
      chunk_target_tokens: String(kb.chunk_target_tokens),
      chunk_overlap_pct: String(kb.chunk_overlap_pct),
    });
    if (kb.embed_profile) {
      setEmbedProfile(kb.embed_profile);
      setTouchedEmbed(true);
    }
    setHydrated(true);
    setSaveState('saved');
  }, [existing.data, hydrated, navigate]);

  /* A draft can sit longer than its files' 24 hours. Check each once on
     resume, and drop the ones Assets no longer has, so step 4 asks for them
     again instead of Finish failing on them. */
  const checkedFiles = useRef(false);
  useEffect(() => {
    if (!hydrated || checkedFiles.current || draftParam === null || files.length === 0) return;
    checkedFiles.current = true;
    void Promise.all(
      files.map((file) =>
        getAsset(file.asset_id).then(
          (asset) => (asset.deleted_at ? null : file),
          () => null,
        ),
      ),
    ).then((kept) => {
      const live = kept.filter((file): file is DraftFile => file !== null);
      if (live.length < files.length) {
        setFiles(live);
        const gone = files.length - live.length;
        toast(
          `${gone} uploaded file${gone === 1 ? ' has' : 's have'} passed 24 hours and been deleted. Upload ${gone === 1 ? 'it' : 'them'} again.`,
          'error',
        );
      }
    });
  }, [hydrated, draftParam, files, toast]);

  /* ---- what the page knows ------------------------------------------------- */

  const chosenProvider = (providers.data?.items ?? []).find(
    (extension) => extension.name === providerChoice.provider,
  );
  // A provider that does not take documents from Tamtree fills itself (O5).
  // A provider whose uploads depend on the service behind it (core `http`)
  // offers an `ingest` switch instead, and that switch decides.
  const takesDocuments =
    backing === 'vector_store' ||
    Boolean(chosenProvider?.capabilities?.ingest) ||
    providerChoice.config.config.ingest === true;
  const hasHome =
    backing === 'provider'
      ? providerChoice.provider !== null
      : storage.vector_store_connection_id !== null;

  const tiles: Tile[] = useMemo(() => {
    const fromInventory = (sources.data?.items ?? [])
      .filter((extension) => extension.enabled)
      /* The intrinsic tiles win over an inventory entry of the same kind:
         `upload` is registered as a source too (ingest resolves a document's
         `content_ref` through it), and showing both was two tiles for one
         thing, of which only the intrinsic one opened the dropzone. */
      .filter((extension) => !INTRINSIC_KINDS.has(extension.name))
      .map((extension) => ({
        kind: extension.name,
        title: extension.manifest.display_name || extension.name,
        description: extension.manifest.description,
      }));
    return [...INTRINSIC_TILES, ...fromInventory];
  }, [sources.data]);
  const selected = tiles.find((tile) => tile.kind === kind) ?? null;
  const uploading = staged.some((entry) => entry.status === 'uploading');

  const done = stepsDone({
    saved: kbId !== null && savedName.trim() !== '',
    useCase,
    hasHome,
    takesDocuments,
    kind,
    intrinsic: Boolean(selected?.intrinsic),
    files: files.length,
    uploading,
    text,
    url,
  });
  const doneCount = done.filter(Boolean).length;
  /** Step `n` (1-based) is open once every step before it is done. */
  const stateOf = (n: number): WizardStepState => {
    if (n <= 4 && done[n - 1]) return 'done';
    return done.slice(0, n - 1).every(Boolean) ? 'open' : 'locked';
  };
  /** The first unfinished step before `n` — what the locked line names. */
  const blockerOf = (n: number) => done.slice(0, n - 1).findIndex((value) => !value) + 1;

  /* ---- step 1: the draft comes into being ---------------------------------- */

  const saveName = useMutation({
    mutationFn: async (next: string) => {
      if (kbId === null) {
        return createKnowledgeBase({
          name: next,
          description: description.trim(),
          status: 'draft',
          draft: { step: 1 },
          embed_profile: embedProfile === WORKSPACE_DEFAULT ? '' : embedProfile,
        });
      }
      return updateKnowledgeBase(kbId, { name: next, description: description.trim() });
    },
    onSuccess: (kb) => {
      setNameError(null);
      setSavedName(kb.name);
      setSavedDescription(kb.description ?? '');
      setSaveState('saved');
      if (kbId === null) {
        setKbId(kb.id);
        // The draft has an address now: Back and the listing can return here.
        setParams({ draft: kb.id }, { replace: true });
        void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      }
    },
    onError: (error) => {
      setNameError(
        error instanceof ApiError && error.status === 409
          ? 'A knowledge base with this name already exists. Choose another.'
          : 'Couldn’t save the name. Try again.',
      );
    },
  });
  const commitName = () => {
    const next = name.trim();
    if (
      next === '' ||
      (next === savedName && description.trim() === savedDescription) ||
      saveName.isPending
    )
      return;
    saveName.mutate(next);
  };

  /* ---- autosave ------------------------------------------------------------ */

  const draftState: KnowledgeDraftState = {
    step: doneCount,
    use_case: useCase,
    source_kind: kind,
    url,
    text,
    files,
  };
  const binding = !hasHome
    ? null
    : backing === 'provider'
      ? {
          backing: 'provider' as const,
          provider: providerChoice.provider,
          provider_config: providerConfigOf(providerChoice),
        }
      : {
          backing: 'vector_store' as const,
          vector_store_connection_id: storage.vector_store_connection_id,
        };
  const payload = {
    draft: draftState,
    embed_profile: embedProfile === WORKSPACE_DEFAULT ? '' : embedProfile,
    pipeline: backing === 'provider' ? null : storedPipeline(pipelineDraft.pipeline),
    query_pipeline: storedQueryPipeline(pipelineDraft.query),
    ...(backing === 'vector_store' &&
      splitValid && {
        chunk_strategy: split.chunk_strategy,
        chunk_target_tokens: Number(split.chunk_target_tokens),
        chunk_overlap_pct: Number(split.chunk_overlap_pct),
      }),
  };
  const payloadKey = JSON.stringify(payload);
  const bindingKey = JSON.stringify(binding);
  const lastSaved = useRef<{ payload: string; binding: string } | null>(null);

  const save = useCallback(async () => {
    if (kbId === null || !hydrated) return;
    const previous = lastSaved.current;
    if (previous && previous.payload === payloadKey && previous.binding === bindingKey) return;
    // A binding is sent only when it changed: rebinding re-validates the
    // connection and, for a populated base, would purge the old store.
    const body = {
      ...(JSON.parse(payloadKey) as typeof payload),
      ...(binding && previous?.binding !== bindingKey ? binding : {}),
    };
    setSaveState('saving');
    try {
      await updateKnowledgeBase(kbId, body);
      lastSaved.current = { payload: payloadKey, binding: bindingKey };
      setSaveState('saved');
    } catch {
      setSaveState('error');
    }
    // `binding` is derived from `bindingKey`; the key is the dependency.
  }, [kbId, hydrated, payloadKey, bindingKey]);

  useEffect(() => {
    if (kbId === null || !hydrated) return;
    const timer = window.setTimeout(() => void save(), AUTOSAVE_MS);
    return () => window.clearTimeout(timer);
  }, [kbId, hydrated, payloadKey, bindingKey, save]);

  /* Leaving inside the debounce must not drop the last change (an upload that
     finished a moment before the person clicked away): send it on the way out.
     The request outlives the page; a no-op when nothing is pending. */
  const saveOnLeave = useRef(save);
  saveOnLeave.current = save;
  useEffect(() => () => void saveOnLeave.current(), []);

  /** A change the server has not been sent yet: "Draft saved" would be a lie. */
  const unsaved =
    kbId !== null &&
    hydrated &&
    (lastSaved.current?.payload !== payloadKey || lastSaved.current?.binding !== bindingKey);

  /* ---- step 2 -------------------------------------------------------------- */

  const offeredCards = USE_CASES.filter((card) => missingFor(card, installed).length === 0);
  const lockedCards = USE_CASES.filter((card) => missingFor(card, installed).length > 0);
  // A draft from before 5a may hold the retired "Something else" card, which
  // set exactly the defaults.
  const startsFromDefaults = useCase === NO_USE_CASE || useCase === RETIRED_DEFAULTS_CARD;
  const chooseUseCase = (id: string) => {
    // 4.8: a card fills step 5 in; one edited since is not replaced silently.
    const edited = JSON.stringify(pipelineDraft) !== JSON.stringify(presetPipeline.current);
    if (
      edited &&
      !window.confirm('This replaces the changes you made in step 5 with this choice’s. Continue?')
    )
      return;
    if (id === NO_USE_CASE) {
      // 4.8: "Start from the defaults" undoes what an earlier card chose, rather than
      // keeping its store and stages under a choice that says none.
      const defaults = { pipeline: DEFAULT_PIPELINE, query: DEFAULT_QUERY_PIPELINE };
      setUseCase(NO_USE_CASE);
      setBacking('vector_store');
      setProviderChoice(NO_PROVIDER);
      setPipelineDraft(defaults);
      presetPipeline.current = defaults;
      return;
    }
    const card = USE_CASES.find((entry) => entry.id === id);
    if (!card) return;
    const preset = presetFor(card, installed);
    setUseCase(id);
    setBacking(preset.backing);
    setPipelineDraft({ pipeline: preset.pipeline, query: preset.query });
    presetPipeline.current = { pipeline: preset.pipeline, query: preset.query };
    if (preset.backing === 'provider') {
      setProviderChoice({ ...NO_PROVIDER, provider: preset.provider });
    }
  };

  /* ---- step 4: uploads go to Assets › knowledge first ---------------------- */

  const addFiles = (next: StagedFile[]) => {
    const ready = next.filter((entry) => entry.status === 'pending');
    setStaged((prev) => [
      ...prev.filter((entry) => entry.status !== 'error'),
      ...next.map((entry) =>
        entry.status === 'pending' ? { ...entry, status: 'uploading' as const } : entry,
      ),
    ]);
    for (const entry of ready) {
      uploadAsset(entry.file, { folder: KNOWLEDGE_FOLDER })
        .then((asset) => {
          setStaged((prev) => prev.filter((item) => item.file !== entry.file));
          setFiles((prev) => [
            ...prev,
            {
              asset_id: asset.id,
              name: asset.name,
              size_bytes: asset.size_bytes,
              mime_type: asset.mime_type,
            },
          ]);
        })
        .catch((error: unknown) => {
          setStaged((prev) =>
            prev.map((item) =>
              item.file === entry.file
                ? {
                    ...item,
                    status: 'error' as const,
                    error: error instanceof Error ? error.message : 'Upload failed',
                  }
                : item,
            ),
          );
        });
    }
  };

  /* ---- finish -------------------------------------------------------------- */

  const documents = (): DocumentCreate[] => {
    if (!takesDocuments) return [];
    if (kind === 'upload') {
      return files.map((file) => ({
        source_kind: 'upload',
        asset_id: file.asset_id,
        filename: file.name,
        mime_type: file.mime_type,
      }));
    }
    if (kind === 'text') {
      return text.trim()
        ? [
            {
              source_kind: 'upload',
              text: text.trim(),
              filename: defaultPasteFilename(text),
              mime_type: pasteMimeType(defaultPasteFilename(text)),
            },
          ]
        : [];
    }
    if (kind === 'url' || kind === 'crawl') {
      return url.trim() ? [{ source_kind: kind, url: url.trim() }] : [];
    }
    // Every other source is configured on the base's own page, where its
    // manifest can render its own params.
    return [];
  };

  const finish = useMutation({
    mutationFn: async () => {
      if (kbId === null) throw new Error('nothing to finish');
      // Whatever the debounce has not sent yet, then the base goes live.
      await save();
      const kb: KnowledgeBase = await publishKnowledgeBase(kbId);
      const queued = documents();
      let failed = 0;
      let expired = 0;
      for (const document of queued) {
        try {
          await createDocument(kb.id, document);
        } catch (error) {
          if (error instanceof ApiError && error.code === 'asset_expired') expired += 1;
          else failed += 1;
        }
      }
      return { kb, queued: queued.length - failed - expired, failed, expired };
    },
    onSuccess: ({ kb, queued, failed, expired }) => {
      void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      if (expired > 0) {
        toast(
          `Created “${kb.name}”, but ${expired} file${expired === 1 ? ' had' : 's had'} passed 24 hours. Upload ${expired === 1 ? 'it' : 'them'} again from its page.`,
          'error',
        );
      } else if (failed > 0) {
        toast(`Created “${kb.name}”, but ${failed} document(s) couldn’t be added.`, 'error');
      } else {
        toast(
          queued > 0
            ? `Created “${kb.name}” — indexing ${queued} document${queued === 1 ? '' : 's'}.`
            : `Created “${kb.name}”.`,
          'success',
        );
      }
      // `replace`, so Back from the detail page returns to the listing rather
      // than to the wizard of a base that is no longer a draft.
      navigate(`/knowledge/${kb.id}`, { replace: true });
    },
    onError: (error) =>
      toast(
        error instanceof ApiError && error.code === 'needs_storage'
          ? 'Choose where this knowledge lives before finishing.'
          : 'Couldn’t finish the knowledge base.',
        'error',
      ),
  });
  // 4.8: a model too wide for the store, or a metric it lacks, holds Finish.
  const canFinish =
    done.every(Boolean) && !finish.isPending && !uploading && !(backing === 'vector_store' && fit === false);

  /* ---- leaving ------------------------------------------------------------- */

  /* Once the draft exists everything is saved as it changes, so leaving loses
     nothing. Before that, a typed name is the only thing to lose. */
  const dirty = kbId === null && name.trim() !== '';
  // A full page unload cannot be relied on to finish the flush, so it warns
  // while a save is pending too; in-app navigation flushes and needs no guard.
  const unloadRisk = dirty || unsaved;
  useEffect(() => {
    if (!unloadRisk) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [unloadRisk]);

  usePageHeader({ title: 'New Knowledge Base', icon: BookOpen, back: '/knowledge' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this knowledge base?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  if (draftParam !== null && !hydrated) {
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <PageHeader
            sticky
            back={{ to: '/knowledge', label: 'Knowledge' }}
            title="New knowledge base"
          />
          {existing.isError ? (
            <Notice tone="error" title="Couldn’t open this draft">
              It may have been deleted. <Link to="/knowledge">Back to Knowledge</Link>
            </Notice>
          ) : (
            <p className="text-sm text-ink-3">Opening your draft…</p>
          )}
        </div>
      </div>
    );
  }

  const saveLabel =
    saveState === 'saving' || (unsaved && saveState !== 'error')
      ? 'Saving…'
      : saveState === 'error'
        ? 'Couldn’t save'
        : saveState === 'saved'
          ? 'Draft saved'
          : null;

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/knowledge', label: 'Knowledge', onClick: guardLeave ?? undefined }}
          title={savedName || 'New knowledge base'}
          lede="Your own documents, for agents to search and answer from. It saves as you go."
          docs="user-guide/agents-and-ai/knowledge-bases"
          actions={
            <div className="flex items-center gap-3">
              {kbId !== null && <Badge tone="warn">Draft</Badge>}
              {saveLabel && (
                <span
                  role="status"
                  className={cn('text-xs', saveState === 'error' ? 'text-danger-ink' : 'text-ink-3')}
                >
                  {saveLabel}
                </span>
              )}
              {/* Journey review (2026-12-13, decided 5d): one Finish, at the end
                  of step 5 where the steps lead. The hero's copy sat greyed out
                  above four unfinished steps and read as a second way through.
                  The hero says how far along the setup is instead. */}
              <span className="text-sm text-ink-2 tabular-nums" data-testid="wizard-progress">
                {doneCount} of 5 steps done
              </span>
            </div>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {/* 1 — the name is the person's, never a guess. */}
            <WizardStep
              number={1}
              icon={Tag}
              title={STEP_TITLES[0]}
              description="What your team will call it. You can change it later."
              state={stateOf(1)}
            >
              <form
                className="flex flex-col gap-3 p-5"
                onSubmit={(event) => {
                  event.preventDefault();
                  commitName();
                }}
              >
                <Field
                  htmlFor="kb-name"
                  label="Name"
                  error={nameError ?? undefined}
                  hint={
                    kbId === null
                      ? 'Saving the name starts a draft. Nothing can use it until you finish.'
                      : undefined
                  }
                >
                  {(field) => (
                    <Input
                      {...field}
                      value={name}
                      placeholder="Product handbook"
                      maxLength={200}
                      onChange={(event) => {
                        setName(event.target.value);
                        setNameError(null);
                      }}
                      onBlur={() => kbId !== null && commitName()}
                    />
                  )}
                </Field>
                <Field
                  htmlFor="kb-description"
                  label="Description (optional)"
                  hint="What it covers. Agents read this to decide whether to search it."
                >
                  {(field) => (
                    <Textarea
                      {...field}
                      rows={2}
                      value={description}
                      placeholder="Our returns, shipping and warranty policies"
                      onChange={(event) => setDescription(event.target.value)}
                      onBlur={() => kbId !== null && commitName()}
                    />
                  )}
                </Field>
                {kbId === null && (
                  <div>
                    <Button type="submit" disabled={name.trim() === '' || saveName.isPending}>
                      {saveName.isPending ? 'Saving…' : 'Save and continue'}
                    </Button>
                  </div>
                )}
                <p className="text-xs text-ink-3">
                  Only agents you attach it to can see this content.
                </p>
              </form>
            </WizardStep>

            {/* 2 */}
            <WizardStep
              number={2}
              icon={Compass}
              title={STEP_TITLES[1]}
              description="Pick the closest fit and we’ll set it up for that. You can change everything it picks."
              state={stateOf(2)}
              lockedBy={blockerOf(2)}
            >
              {/* Journey review (2026-12-13, decided 5a): a card is locked only
                  by what it cannot work without, and the locked ones fold away
                  under "With an extension", so the choices that work right now
                  are the ones in view. What would only improve a card is said
                  under it, with where to get it. */}
              <div className="flex flex-col gap-3 p-5">
                <div className="grid gap-2 sm:grid-cols-2" data-testid="use-cases">
                  {offeredCards.map((card) => (
                    <UseCaseCard
                      key={card.id}
                      card={card}
                      selected={useCase === card.id}
                      onChoose={() => chooseUseCase(card.id)}
                      improvements={improvementsFor(card, installed).map((need) => need.label)}
                    />
                  ))}
                  <button
                    type="button"
                    aria-pressed={startsFromDefaults}
                    onClick={() => chooseUseCase(NO_USE_CASE)}
                    className={cn(
                      'flex flex-col items-start gap-0.5 rounded border p-3 text-left',
                      startsFromDefaults ? 'border-brand bg-surface' : 'border-line-2 bg-nested',
                    )}
                  >
                    <span className="text-sm font-medium text-ink">Start from the defaults</span>
                    <span className="text-xs text-ink-3">
                      None of these fits: choose each setting yourself, as you go.
                    </span>
                  </button>
                </div>
                {lockedCards.length > 0 && (
                  <Disclosure
                    dense
                    title={`With an extension (${lockedCards.length})`}
                    defaultOpen={lockedCards.some((card) => card.id === useCase)}
                  >
                    <div className="grid gap-2 sm:grid-cols-2" data-testid="use-cases-locked">
                      {lockedCards.map((card) => (
                        <UseCaseCard
                          key={card.id}
                          card={card}
                          selected={useCase === card.id}
                          onChoose={() => chooseUseCase(card.id)}
                          missing={missingFor(card, installed).map((need) => need.label)}
                        />
                      ))}
                    </div>
                  </Disclosure>
                )}
              </div>
            </WizardStep>

            {/* 3 — ADR D1: where it lives is a decision, not plumbing. */}
            <WizardStep
              number={3}
              icon={Settings2}
              title={STEP_TITLES[2]}
              description="Your knowledge is kept only in a store you connect, or by a provider that keeps it for you. Tamtree keeps no copy."
              state={stateOf(3)}
              lockedBy={blockerOf(3)}
            >
              <div className="flex flex-col gap-3 p-5">
                <div className="flex gap-2" role="radiogroup" aria-label="Where it lives">
                  {(
                    [
                      ['vector_store', 'A vector store you connect'],
                      ['provider', 'A knowledge provider'],
                    ] as const
                  ).map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      role="radio"
                      aria-checked={backing === value}
                      onClick={() => setBacking(value)}
                      className={cn(
                        'rounded-btn border px-3 py-1.5 text-sm',
                        backing === value
                          ? 'border-brand bg-surface text-ink'
                          : 'border-line-2 text-ink-2 hover:border-line-strong',
                      )}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {backing === 'vector_store' ? (
                  <>
                    <StoragePicker value={storage} onChange={setStorage} idPrefix="kb" />
                    {/* Journey review (2026-12-13, decided 5c): the model that makes
                        the vectors is chosen with the store that holds them. It used
                        to sit folded in step 5, so the rail named a model nobody had
                        picked. Both are fixed once documents are indexed, and
                        Settings groups them as "Storage & embedding" too. */}
                    <Field
                      htmlFor="kb-embed"
                      label="Embedding model"
                      hint={
                        embedHead && embedProfile === embedHead.name && !touchedEmbed
                          ? 'From the Embedding collection. It is copied here, not followed — reordering that collection later won’t move this base.'
                          : 'Fixed once documents are indexed — changing it later means re-indexing.'
                      }
                    >
                      <EmbeddingProfileSelect
                        id="kb-embed"
                        value={embedProfile}
                        onChange={(next) => {
                          setTouchedEmbed(true);
                          setEmbedProfile(next);
                        }}
                      />
                    </Field>
                    {/* 4.8: no model yet, or one that doesn't fit the store:
                        add one here rather than leaving for the Models page. */}
                    <button
                      type="button"
                      className="self-start text-sm text-brand-ink hover:underline"
                      onClick={() => setAddingModel(true)}
                    >
                      Add an embedding model
                    </button>
                    {/* 4.8: the chosen model against the chosen store. */}
                    <StoreFitNotice
                      connectionId={storage.vector_store_connection_id}
                      embedProfile={embedProfile === WORKSPACE_DEFAULT ? '' : embedProfile}
                      onVerdict={setFit}
                    />
                  </>
                ) : (
                  <ProviderPicker value={providerChoice} onChange={setProviderChoice} />
                )}
              </div>
            </WizardStep>

            {/* 4 */}
            <WizardStep
              number={4}
              icon={FileUp}
              title={STEP_TITLES[3]}
              description="Pick where the content comes from. You can add more later, and from other sources."
              state={stateOf(4)}
              lockedBy={blockerOf(4)}
              actions={
                takesDocuments &&
                selected && (
                  <Button variant="ghost" size="sm" onClick={() => setKind(null)}>
                    Choose something else
                  </Button>
                )
              }
            >
              <div className="p-5">
                {!takesDocuments ? (
                  <p className="text-sm text-ink-2">
                    Not needed — {chosenProvider?.manifest.display_name ?? 'this provider'} fills
                    itself from its own sources.
                  </p>
                ) : (
                  <>
                    {sources.isError && (
                      <Notice
                        tone="warn"
                        title="Couldn’t load the installed sources"
                        className="mb-4"
                      >
                        Upload and paste still work.
                      </Notice>
                    )}

                    {!selected ? (
                      <div className="flex flex-col gap-3">
                        <div className="grid gap-3 sm:grid-cols-2">
                          {tiles.map((tile) => (
                            <button
                              key={tile.kind}
                              type="button"
                              onClick={() => setKind(tile.kind)}
                              className="flex flex-col items-start gap-1 rounded-md border border-line-2 bg-nested p-4 text-left hover:border-brand hover:bg-hover"
                            >
                              <span className="flex items-center gap-2 text-sm font-medium text-ink">
                                <TileIcon kind={tile.kind} />
                                {tile.title}
                              </span>
                              <span className="line-clamp-2 text-xs text-ink-3">
                                {tile.description}
                              </span>
                            </button>
                          ))}
                        </div>
                        <div>
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-pressed={kind === CONTENT_LATER}
                            onClick={() => setKind(CONTENT_LATER)}
                          >
                            {kind === CONTENT_LATER
                              ? 'Adding content later'
                              : 'I’ll add content later'}
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="flex flex-col gap-4">
                        <p className="flex items-center gap-2 text-sm font-medium text-ink">
                          <TileIcon kind={selected.kind} />
                          {selected.title}
                        </p>

                        {selected.intrinsic === 'upload' && (
                          <>
                            <Notice tone="info" title="Uploads are kept for 24 hours">
                              Files you upload here go to{' '}
                              <Link to="/assets?folder=knowledge" className="underline">
                                Assets › knowledge
                              </Link>
                              , where they wait to be indexed when you finish. They are deleted
                              24 hours after upload — finish within a day, or upload them again.
                            </Notice>
                            <Dropzone
                              staged={staged}
                              onAdd={addFiles}
                              accept={uploadRules.accept}
                              maxBytes={uploadRules.maxBytes}
                              hint={uploadRules.hint}
                              label="Choose documents"
                            />
                            {files.length > 0 && (
                              <ul
                                className="flex flex-col divide-y divide-line rounded border border-line"
                                aria-label="Uploaded to Assets"
                              >
                                {files.map((file) => (
                                  <li
                                    key={file.asset_id}
                                    className="flex items-center justify-between gap-3 px-3 py-2 text-sm"
                                  >
                                    <span className="min-w-0 truncate text-ink">{file.name}</span>
                                    <span className="flex shrink-0 items-center gap-3 text-xs text-ink-3">
                                      <span className="text-good-ink">In Assets</span>
                                      {formatBytes(file.size_bytes)}
                                      <button
                                        type="button"
                                        aria-label={`Remove ${file.name}`}
                                        onClick={() =>
                                          setFiles((prev) =>
                                            prev.filter((item) => item.asset_id !== file.asset_id),
                                          )
                                        }
                                        className="rounded p-0.5 hover:bg-hover"
                                      >
                                        <X className="h-3.5 w-3.5" aria-hidden />
                                      </button>
                                    </span>
                                  </li>
                                ))}
                              </ul>
                            )}
                            {files.length === 0 && !uploading && (
                              <p className="text-xs text-ink-3">
                                Upload at least one file to continue.
                              </p>
                            )}
                          </>
                        )}

                        {selected.intrinsic === 'text' && (
                          <Field htmlFor="kb-text" label="Content">
                            {(field) => (
                              <Textarea
                                {...field}
                                rows={8}
                                value={text}
                                onChange={(event) => setText(event.target.value)}
                                placeholder="Paste the text your agents should be able to answer from."
                              />
                            )}
                          </Field>
                        )}

                        {(selected.kind === 'url' || selected.kind === 'crawl') && (
                          <Field htmlFor="kb-url" label="Address">
                            {(field) => (
                              <Input
                                {...field}
                                placeholder="https://docs.example.com/"
                                value={url}
                                onChange={(event) => setUrl(event.target.value)}
                              />
                            )}
                          </Field>
                        )}

                        {!selected.intrinsic &&
                          selected.kind !== 'url' &&
                          selected.kind !== 'crawl' && (
                            <p className="text-sm text-ink-2">
                              You’ll set this source up on the knowledge base’s own page, where it
                              can ask for exactly what it needs.
                            </p>
                          )}
                      </div>
                    )}
                  </>
                )}
              </div>
            </WizardStep>

            {/* 5 */}
            <WizardStep
              number={5}
              icon={Workflow}
              title={STEP_TITLES[4]}
              description="The stages each document goes through on its way in, and how it is cut into pieces. A card in step 2 fills these in; change anything. How questions are searched is set later, under Settings."
              state={stateOf(5)}
              lockedBy={blockerOf(5)}
            >
              <div className="flex flex-col gap-4 p-5">
                <PipelineSettings
                  kb={
                    {
                      id: kbId ?? 'new',
                      backing,
                      vector_store: storage.vector_store,
                      provider: providerChoice.provider,
                      embed_profile: embedProfile === WORKSPACE_DEFAULT ? '' : embedProfile,
                      last_synced_at: null,
                    } as KnowledgeBase
                  }
                  value={pipelineDraft}
                  onChange={setPipelineDraft}
                  context="wizard"
                  splitting={
                    <SplitControls
                      idSuffix={kbId ?? 'new'}
                      value={split}
                      onChange={(patch) => setSplit((current) => ({ ...current, ...patch }))}
                    />
                  }
                />


                <div className="flex items-center gap-3">
                  <Button disabled={!canFinish} onClick={() => finish.mutate()}>
                    {finish.isPending ? 'Finishing…' : 'Finish'}
                  </Button>
                  <span className="text-xs text-ink-3">
                    Finishing makes it usable by agents and workflows, and starts indexing.
                  </span>
                </div>
              </div>
            </WizardStep>
          </div>

          <NewModelProfileDrawer
            isOpen={addingModel}
            modality="embedding"
            onClose={() => setAddingModel(false)}
            onCreated={(profile) => {
              setAddingModel(false);
              setTouchedEmbed(true);
              setEmbedProfile(profile.name);
              void queryClient.invalidateQueries({ queryKey: ['model-profiles', 'embedding'] });
            }}
          />

          <div className={DETAIL_RAIL_SCROLLING}>
            <KnowledgeIndexedWithEmpty
              modelLabel={embedProfile === WORKSPACE_DEFAULT ? 'Workspace default' : embedProfile}
              storeLabel={
                // 4.8: the connection's own name, which is what the person chose.
                connectionName ??
                (storage.vector_store || 'Not chosen yet')
              }
            />
          </div>
        </div>
      </div>
    </div>
  );
}

function TileIcon({ kind }: { kind: string }) {
  const Icon = kind === 'upload' ? FileUp : kind === 'text' ? Type : Link2;
  return <Icon className="h-4 w-4 text-ink-3" aria-hidden />;
}

/** One "What is this knowledge for?" card: offered with what would improve it,
 *  or locked with what it needs (journey review 5a). */
function UseCaseCard({
  card,
  selected,
  onChoose,
  improvements = [],
  missing = [],
}: {
  card: UseCase;
  selected: boolean;
  onChoose: () => void;
  improvements?: string[];
  missing?: string[];
}) {
  const locked = missing.length > 0;
  return (
    <div
      className={cn(
        'flex flex-col gap-1 rounded border p-3',
        selected ? 'border-brand bg-surface' : 'border-line-2 bg-nested',
        locked && 'opacity-80',
      )}
    >
      <button
        type="button"
        disabled={locked}
        aria-pressed={selected}
        onClick={onChoose}
        className="flex flex-col items-start gap-0.5 text-left disabled:cursor-not-allowed"
      >
        <span className="text-sm font-medium text-ink">{card.title}</span>
        <span className="text-xs text-ink-3">{card.description}</span>
      </button>
      {(locked || improvements.length > 0) && (
        <span className="text-xs text-ink-3">
          {locked ? 'Needs' : 'Better with'} {(locked ? missing : improvements).join(' and ')}.{' '}
          <Link to="/extensions" className="text-brand-ink hover:underline">
            {locked ? 'Install from Extensions' : 'See Extensions'}
          </Link>
        </span>
      )}
    </div>
  );
}

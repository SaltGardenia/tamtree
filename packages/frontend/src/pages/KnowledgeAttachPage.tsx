/**
 * /knowledge/attach — a knowledge base over a collection you already have
 * (knowledge indexing Phase 6, ADR D3).
 *
 * The other way in builds a collection from documents. This one names a
 * collection that some other pipeline fills, on one of the workspace's
 * vector-store connections, and says how its points read as passages: which
 * payload field holds the text, which the title and the link, which to keep
 * as metadata. The fields are guessed from the collection's own payload, and
 * the server checks the choice (and the embedding model's width) before it
 * saves. Tamtree only ever searches it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Database, Link2, Library, ScanText } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import { EmbeddingProfileSelect, WORKSPACE_DEFAULT } from '../components/knowledge/EmbeddingProfileSelect';
import {
  Button,
  Checkbox,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  Field,
  Input,
  Notice,
  PageHeader,
  RailEmpty,
  RailStat,
  RailWidget,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  useToast,
} from '../components/ui';
import { usePageHeader } from '../layouts/AppShell';
import { ApiError } from '../lib/api';
import { type AttachedCollection, createKnowledgeBase } from '../lib/knowledge';
import {
  describeConnectionCollection,
  listConnectionCollections,
  listVectorStoreConnections,
} from '../lib/vectorStores';

const NONE = '__none__';
const count = new Intl.NumberFormat('en');

/** Payload names that usually hold each part of a passage, best first. */
const GUESSES: Record<'text_field' | 'title_field' | 'uri_field' | 'id_field', string[]> = {
  text_field: ['text', 'content', 'page_content', 'body', 'chunk', 'document', 'passage'],
  title_field: ['title', 'heading', 'name', 'document_title', 'filename'],
  uri_field: ['url', 'uri', 'source', 'link', 'href', 'path'],
  id_field: ['document_id', 'doc_id', 'source_id', 'parent_id'],
};

/** A first mapping from the collection's own fields (ADR D3: auto-filled). */
export function guessMapping(
  collection: string,
  fields: readonly string[],
  vectors: readonly string[],
): AttachedCollection {
  const lower = new Map(fields.map((field) => [field.toLowerCase(), field]));
  const pick = (key: keyof typeof GUESSES) =>
    GUESSES[key].map((name) => lower.get(name)).find(Boolean) ?? '';
  const text = pick('text_field');
  const title = pick('title_field');
  const uri = pick('uri_field');
  const id = pick('id_field');
  const used = new Set([text, title, uri, id]);
  return {
    collection,
    vector: vectors[0] ?? '',
    text_field: text,
    title_field: title,
    uri_field: uri,
    id_field: id,
    metadata_fields: fields.filter((field) => !used.has(field)).slice(0, 10),
  };
}

function FieldSelect({
  id,
  value,
  fields,
  onChange,
  optional = true,
}: {
  id: string;
  value: string;
  fields: readonly string[];
  onChange: (next: string) => void;
  optional?: boolean;
}) {
  return (
    <Select value={value || NONE} onValueChange={(next) => onChange(next === NONE ? '' : next)}>
      <SelectTrigger id={id}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {optional && <SelectItem value={NONE}>None</SelectItem>}
        {!optional && !value && <SelectItem value={NONE}>Choose a field</SelectItem>}
        {fields.map((field) => (
          <SelectItem key={field} value={field}>
            {field}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function KnowledgeAttachPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  usePageHeader({ title: 'Attach a collection', icon: Library, back: '/knowledge' });

  const [name, setName] = useState('');
  const [connectionId, setConnectionId] = useState('');
  const [collection, setCollection] = useState('');
  const [mapping, setMapping] = useState<AttachedCollection | null>(null);
  const [embedProfile, setEmbedProfile] = useState(WORKSPACE_DEFAULT);

  const connections = useQuery({
    queryKey: ['vector-store-connections'],
    queryFn: listVectorStoreConnections,
  });
  const collections = useQuery({
    queryKey: ['connection-collections', connectionId],
    queryFn: () => listConnectionCollections(connectionId),
    enabled: connectionId !== '',
    retry: false,
  });
  const described = useQuery({
    queryKey: ['connection-collection', connectionId, collection],
    queryFn: () => describeConnectionCollection(connectionId, collection),
    enabled: connectionId !== '' && collection !== '',
    retry: false,
  });
  const info = described.data;
  // A first mapping as soon as the collection is known; the person adjusts it.
  useEffect(() => {
    if (info && mapping === null) setMapping(guessMapping(info.name, info.fields, info.vectors));
  }, [info, mapping]);
  const set = (patch: Partial<AttachedCollection>) =>
    setMapping((current) => (current ? { ...current, ...patch } : current));
  // A field already read as the text, title, link or document is not offered
  // again as metadata, and is not sent as metadata if it was ticked before
  // being mapped.
  const mapped = new Set(
    mapping
      ? [mapping.text_field, mapping.title_field, mapping.uri_field, mapping.id_field].filter(Boolean)
      : [],
  );
  const metadataChoices = (info?.fields ?? []).filter((field) => !mapped.has(field));

  const create = useMutation({
    mutationFn: () =>
      createKnowledgeBase({
        name: name.trim(),
        embed_profile: embedProfile === WORKSPACE_DEFAULT ? '' : embedProfile,
        backing: 'vector_store',
        vector_store_connection_id: connectionId,
        mode: 'attached',
        attached: {
          ...mapping!,
          metadata_fields: mapping!.metadata_fields.filter((field) => !mapped.has(field)),
        },
      }),
    onSuccess: (kb) => {
      void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      toast(`Attached “${kb.name}”.`, 'success');
      navigate(`/knowledge/${kb.id}`, { replace: true });
    },
  });
  const canCreate =
    name.trim() !== '' && mapping !== null && mapping.text_field !== '' && !create.isPending;

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/knowledge', label: 'Knowledge' }}
          title="Attach a collection"
          lede="Search a collection you already fill elsewhere. Tamtree reads it and never writes to it."
          docs="user-guide/agents-and-ai/knowledge-bases"
          actions={
            <Button disabled={!canCreate} onClick={() => create.mutate()}>
              {create.isPending ? 'Attaching…' : 'Attach'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {create.isError && (
              <Notice tone="error" title="Couldn’t attach it">
                {create.error instanceof ApiError ? create.error.message : 'Something went wrong.'}
              </Notice>
            )}

            <Section
              density="page"
              icon={Database}
              title="Where it is"
              description="The connection that reaches the store, and the collection in it."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field htmlFor="attach-name" label="Name" hint="What agents and people call it here.">
                  {(field) => (
                    <Input {...field} value={name} onChange={(event) => setName(event.target.value)} />
                  )}
                </Field>
                <Field htmlFor="attach-connection" label="Connection">
                  <Select
                    value={connectionId || NONE}
                    onValueChange={(next) => {
                      setConnectionId(next === NONE ? '' : next);
                      setCollection('');
                      setMapping(null);
                    }}
                  >
                    <SelectTrigger id="attach-connection">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={NONE}>Choose a connection</SelectItem>
                      {(connections.data?.items ?? []).map((row) => (
                        <SelectItem key={row.id} value={row.id}>
                          {row.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                {collections.isError && (
                  <Notice tone="warn" title="This connection can’t attach a collection">
                    {collections.error instanceof ApiError ? collections.error.message : null}
                  </Notice>
                )}
                {collections.data && collections.data.items.length === 0 && (
                  <Notice tone="info" title="Nothing here to attach">
                    This connection has no collections besides the ones Tamtree made for its own
                    knowledge bases, which are not offered: attaching one would read it twice.
                  </Notice>
                )}
                {collections.data && collections.data.items.length > 0 && (
                  <Field htmlFor="attach-collection" label="Collection">
                    <Select
                      value={collection || NONE}
                      onValueChange={(next) => {
                        setCollection(next === NONE ? '' : next);
                        setMapping(null);
                      }}
                    >
                      <SelectTrigger id="attach-collection">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NONE}>Choose a collection</SelectItem>
                        {collections.data.items.map((item) => (
                          <SelectItem key={item} value={item}>
                            {item}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
              </div>
            </Section>

            {info && mapping && (
              <Section
                density="page"
                icon={ScanText}
                title="How its points read"
                description="Which field of each point holds the passage, and which say where it came from. Guessed from the collection; check them."
              >
                <div className="flex flex-col gap-4 p-5">
                  {info.vectors.length > 0 && (
                    <Field htmlFor="attach-vector" label="Vector">
                      <FieldSelect
                        id="attach-vector"
                        value={mapping.vector}
                        fields={info.vectors}
                        optional={false}
                        onChange={(vector) => set({ vector })}
                      />
                    </Field>
                  )}
                  <Field htmlFor="attach-text" label="Text" hint="The passage itself. Points without it are skipped.">
                    <FieldSelect
                      id="attach-text"
                      value={mapping.text_field}
                      fields={info.fields}
                      optional={false}
                      onChange={(text_field) => set({ text_field })}
                    />
                  </Field>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field htmlFor="attach-title" label="Title">
                      <FieldSelect
                        id="attach-title"
                        value={mapping.title_field}
                        fields={info.fields}
                        onChange={(title_field) => set({ title_field })}
                      />
                    </Field>
                    <Field htmlFor="attach-uri" label="Link">
                      <FieldSelect
                        id="attach-uri"
                        value={mapping.uri_field}
                        fields={info.fields}
                        onChange={(uri_field) => set({ uri_field })}
                      />
                    </Field>
                  </div>
                  <Field
                    htmlFor="attach-id"
                    label="Document"
                    hint="Groups passages into documents for citations. None uses each point as its own."
                  >
                    <FieldSelect
                      id="attach-id"
                      value={mapping.id_field}
                      fields={info.fields}
                      onChange={(id_field) => set({ id_field })}
                    />
                  </Field>
                  <fieldset className="flex flex-col gap-2">
                    <legend className="mb-1 text-sm text-ink-2">
                      Fields to keep as metadata, for filters and citations
                    </legend>
                    {metadataChoices.map((field) => (
                      <Checkbox
                        key={field}
                        label={field}
                        checked={mapping.metadata_fields.includes(field)}
                        onChange={(event) =>
                          set({
                            metadata_fields: event.target.checked
                              ? [...mapping.metadata_fields, field]
                              : mapping.metadata_fields.filter((kept) => kept !== field),
                          })
                        }
                      />
                    ))}
                  </fieldset>
                </div>
              </Section>
            )}

            {info && (
              <Section
                density="page"
                icon={Link2}
                title="The model that made its vectors"
                description={`Questions are embedded with this model and compared against the collection's ${info.dim}-dimension vectors, so it has to be the one that made them. Attaching checks the width.`}
              >
                <div className="p-5">
                  <Field htmlFor="attach-model" label="Embedding model">
                    <EmbeddingProfileSelect
                      id="attach-model"
                      value={embedProfile}
                      onChange={setEmbedProfile}
                    />
                  </Field>
                </div>
              </Section>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <RailWidget icon={Library} label="Collection">
              {info ? (
                <>
                  <RailStat label="Points" value={<span className="tabular-nums">{count.format(info.count)}</span>} />
                  <RailStat label="Dimensions" value={<span className="tabular-nums">{info.dim}</span>} />
                  <RailStat label="Metric" value={info.metric ?? 'Not reported'} />
                </>
              ) : (
                <RailEmpty>Choose a collection to see what it holds</RailEmpty>
              )}
            </RailWidget>
          </div>
        </div>
      </div>
    </div>
  );
}

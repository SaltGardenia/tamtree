# Changelog

All notable changes to Tamtree are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

New entries go under **[Unreleased]**. When a release is cut, those entries
move into a dated `## [x.y.z]` section; the release automation publishes that
section as the GitHub Release notes (see `RELEASING.md`).

## [Unreleased]

### Added

- **Second factor from an authenticator app.** Any account can turn on
  time-based one-time codes (Google Authenticator, 1Password, Authy and the
  like) and gets ten single-use recovery codes. Signing in then asks for a code
  after the password. A workspace owner can turn a member's factor off if they
  lose both their device and their recovery codes
  (`POST /api/workspaces/members/{user_id}/mfa/reset`). The secret is sealed
  with `TAMTREE_ROOT_KEY`, and `tamtree keys rotate-root` now re-seals it too.
  Turn it on under **Your account → Security**. Adds migration `1795900000`.
- **Sign in with Google, GitHub, GitLab, Microsoft or your own OpenID Connect
  provider.** Set the provider's `TAMTREE_AUTH_*` variables (see
  `deploy/docker/.env.example`) and its button appears on the login page;
  register `$TAMTREE_PUBLIC_URL/api/auth/callback/<provider>` as the callback.
  Signing in this way never opens sign-up: a new person needs an invite, or an
  email domain you list in `TAMTREE_AUTH_DOMAIN_MAP`. An existing account is
  linked by its verified email (not for Microsoft, whose email claim is not
  verified; link it from **Your account → Sign-in methods** instead). Accounts
  with the second factor are still asked for a code. Adds migration
  `1796000000`. Front end adds the `uqr` package (MIT) for the QR code.
- **Database guardrails.** Every API, webhook and worker connection now starts
  with a statement timeout (30 s for requests, 5 min for the worker), a 5 min
  idle-in-transaction timeout and JIT off, so one runaway query or leaked
  transaction can no longer hold a connection and its locks indefinitely. Tune
  them with `TAMTREE_DB_STATEMENT_TIMEOUT`, `TAMTREE_WORKER_DB_STATEMENT_TIMEOUT`,
  `TAMTREE_DB_IDLE_IN_TRANSACTION_TIMEOUT` and `TAMTREE_DB_JIT` (`"0"` turns a
  timeout off). If you run long reports through the API, raise the first one.
- **Slow-query visibility.** The bundled Postgres (Compose and Helm) now
  preloads `pg_stat_statements` and logs statements slower than 500 ms; it
  picks this up on its next restart. `tamtree db top-queries` prints the most
  expensive statements. On an external database, add `pg_stat_statements` to
  `shared_preload_libraries` to use it.
- **Performance checks for contributors.** `make perf-seed` builds a scratch
  database with a synthetic multi-tenant dataset, and `make perf-check` checks
  the query plans of the hot list and lookup queries against it.
- **Quick setup from a release tag.** `make setup-compose TAG=<tag>` and
  `make setup-helm TAG=<tag>` build that release's image and run its own
  Compose file or chart as a separate stack, so you can try several releases
  side by side without touching an existing install. `make setup-ls` lists
  them, `make setup-down` stops one. See "Quick setup from a release tag" in
  `deploy/docker/README.md` and `deploy/helm/README.md`.

### Changed

- **A knowledge base's page has three tabs: Documents, Test and Settings.**
  Testing a question now has the full width of its own tab, with the results
  beside an always-open tuning panel, instead of a narrow box at the side of
  the page. The tab is in the address (`?tab=test`), and unsaved settings are
  kept, and marked on the Settings tab, while you look at the others.
- **The documents list shows how indexing is going.** A summary bar counts
  what is ready, processing, failed or waiting for its file, with a progress
  bar, and each count filters the table. A document being indexed shows how
  many passages are done ("1,200 / 3,400 passages") and when it started; a
  finished one shows when it was indexed; one that has gone quiet for 15
  minutes says it may be stuck. You can stop a queued or running ingest,
  select documents to re-ingest or remove together, and retry every failed one
  at once. Long lists page at 50, the counts at the top stay current while
  documents index, and once something is ready the page suggests what to do
  with it. Adds migration `1796100000` and
  `POST /api/knowledge-bases/{kb_id}/documents/{document_id}/cancel`.
- **Testing a question searches exactly as an agent would.** The Test tab used
  to send every setting as it stood when the page opened, which skipped the
  knowledge base's query steps and went stale after a save. Now an untouched
  test sends nothing extra and the knowledge base's own settings apply. Each
  tuning control says whether its value comes from the knowledge base or was
  changed for this test; a changed test is marked "Testing unsaved settings",
  with Reset, and "Apply to knowledge base" copies the changes into Settings
  for you to save. Results show their raw score beside the match percentage.
  When nothing matches, the page says why — no documents yet, documents still
  indexing, the relevance floor removed them (with how many), or the filters —
  and errors say what to do. Searching without the knowledge base's filters or
  floor, and searching as a particular person, are for people who can change
  the knowledge base.
- **You can see what was indexed.** Clicking a document opens a panel with
  its details, what Tamtree read from its source, and the passages it was
  split into, in order, with their headings and page numbers. A failed
  document shows its error with a Re-ingest button beside it. Each Test result
  has "Open in document", which opens that panel at the matching passage.
  Passages are read back from your vector store, so this needs a store that
  can list them (Qdrant, OpenSearch and the built-in store can); a knowledge
  base backed by a provider, or by a store that cannot, says so. Adds
  `GET /api/knowledge-bases/{kb_id}/documents/{document_id}` and
  `GET /api/knowledge-bases/{kb_id}/documents/{document_id}/chunks`.
- **Vector-store connections obey the egress policy. Action needed if your
  store is on a private network.** Where private addresses are blocked
  (`TAMTREE_EGRESS_BLOCK_PRIVATE`, on by default in production), a Qdrant,
  OpenSearch or other vector-store connection that points at a private
  address is now refused when it is saved, tested or used. If your store runs
  on your private network, list its host in the new
  `TAMTREE_VECTOR_STORE_PRIVATE_HOSTS` (comma-separated; each name also covers
  its subdomains; Helm: `config.vectorStorePrivateHosts`). Compose sets it to
  its bundled `qdrant,opensearch` services, so the bundled stores keep working.
  Connection tests and health checks no longer show a store client's raw error
  text, which could quote internal addresses; they say what to check instead.
- **The image includes the Qdrant and OpenSearch adapters.** A knowledge base
  can be connected to either without rebuilding the image. Neither is a
  default store: you still add a connection and choose it.
- **"Test connection" for a vector store now proves it will work.** It used
  to say "Connected." if anything answered. Now, for Qdrant and OpenSearch, it
  checks the store can be reached and accepts the credential, then creates a
  test collection, writes to it, searches it and removes it, and lists each
  check with what the store can hold (dimensions, distance metrics, keyword and
  hybrid search). Saving a new connection runs the test first and refuses one
  that fails, with "Save without testing" for a store that is down for now.
  Changing a field clears an earlier result, and the form offers a quick way
  to run the store beside Tamtree or set it up in the cloud. Plugin authors:
  a vector store's probe can return the new `StoreProbe`, checked with
  `testing.check_store_probe` (contracts 2.16.0).
- **Qdrant and OpenSearch hold up better under use.** Each connection now
  keeps one client instead of opening a new one for every search and every
  ingest (Qdrant's were never closed). Qdrant collections gain indexes on the
  document and the passage position, added to existing collections on their
  next write, so per-document reads and deletes no longer scan the whole
  collection. Both stores can now read a knowledge base back in order, which
  the "whole knowledge base as context" mode, test-question drafting and the
  coming passage browser need. Plugin authors: `ClientCache` (contracts
  2.16.0) is the shared, bounded client cache.
- **Agents' knowledge searches fit their model.** An agent's searches are
  now packed for the context window of the model that will read them, and its
  instructions describe each attached knowledge base, not only name it, so it
  picks the right one. The "only answer for people allowed to see each passage"
  setting is offered only where a source can tell who may see what (a provider
  that declares it), or where it is already on.
- **One conformance suite for vector stores.** `testing.VectorStoreAdapterContract`
  now carries the behaviour checks core relies on, which used to run only
  inside Tamtree's own test suite: keyword ranking among common words,
  idempotent upserts, `k` and `alpha` in hybrid search, `explain`, metadata
  filters in every mode, tenant isolation under tuning, and refusing a
  collection of another width. A plugin's `tamtree plugin test` now holds it
  to them. Two hooks, `make_tenant` and `established_dim`, cover stores that
  need rows seeded or record a width. Each test uses fresh tenant ids, so the
  suite runs against a real, shared store. The scaffolded vector store is now
  a working in-memory reference that passes it.
- **Writing a vector store plugin.** `tamtree plugin new vector_stores …`
  now scaffolds an adapter that is configured per connection
  (`for_connection`), shares one client per configuration through
  `ClientCache`, tests settings with `probe` and reports `health`, and ships
  a test that runs the conformance suite on a connection-bound adapter. The
  extension inventory says, for each vector store, whether each connection
  gets its own store (`per_connection`) and whether it can attach an existing
  collection (`attach`); Studio marks a store the deployment sets up once as
  "set up by the deployment".
- **Attach a knowledge base to a collection you already have (API).** A
  knowledge base created with `mode: "attached"` reads an existing Qdrant or
  OpenSearch collection on one of your connections, through a field mapping
  (`attached`: the collection, the text field, and optionally the id, title,
  link and metadata fields and the vector name). Attaching checks the
  collection is there, has the text field and vector, and that the embedding
  model makes vectors of the collection's width, and takes the collection's
  distance metric. Agents, workflow search steps and the Test tab search it
  by meaning only (marked `dense-only`). Tamtree never writes to it: adding,
  re-indexing, rebuilding, syncing or deleting documents answers
  `409 attached_read_only`, a workflow's index step into it fails with the
  same reason, and deleting the knowledge base leaves the collection
  untouched. New routes list and describe a connection's collections:
  `GET /api/vector-store-connections/{id}/collections` and
  `…/collections/{collection}`. In Studio, **Knowledge → Attach a
  collection** picks the connection and collection, guesses the field
  mapping from the collection's own payload for you to check, and asks for
  the embedding model that made its vectors. An attached knowledge base's
  page shows where its documents really are, with the collection's size and
  mapping, and offers no add, sync, re-index or rebuild actions. Its
  passages can be browsed there a page at a time, read through the mapping
  (`GET /api/knowledge-bases/{id}/attached/points`).
- **Plugin SDK contracts 2.18.0: attached collections.** Vector store
  adapters can implement `AttachableCollections` (`list_collections`,
  `describe_collection`, `search_attached`) and `AttachedScrollable`
  (`scroll_attached`) to read a collection Tamtree did not create, by its own
  name, through an `AttachedMapping` (text, id, title, link and metadata
  fields, and the vector to search). `attached_chunk` reads one point through
  a mapping, so every adapter maps the same way. `CollectionInfo` gains
  `vectors`. The Qdrant and OpenSearch adapters implement both, and
  `testing.AttachableCollectionsContract` is the conformance suite. Additive:
  plugins pinned to `^2.x` load unchanged. Adds migration `1796500000`
  (`knowledge_bases.mode` and `.attached`), which the next release uses to
  attach a knowledge base to an existing collection.
- **The new knowledge base wizard checks the embedding model against the
  store.** Once storage and a model are chosen, it says "Ready to index:
  1536-d cosine into *your connection*", or that the model's vectors are too
  wide for the store or use a metric it lacks, and holds Finish until that
  is fixed. Adds `POST /api/vector-store-connections/{id}/fit`.
- **Adding documents is one source at a time.** The knowledge base's add
  form has tabs: Upload, Link or site, Service, Folder and Paste (Service and
  Folder only where one is installed or allowed). What is added is what the
  open tab holds; a link typed in one tab no longer wins over text pasted in
  another.
- **Provider-backed knowledge bases get their own settings.** Settings shows
  a Provider section with the provider's configuration and credential, which
  could only be set in the wizard before, and no longer shows splitting or
  vector-store storage, which the provider handles itself. A knowledge base
  with no storage yet (from a template) can be given a provider from its
  page.
- **Answer as an agent in the Test tab.** "Answer with a model or an agent"
  can now answer as one of your agents: its persona, instructions and model,
  from the same passages (its tools are not run), so you can see what that
  agent would say. `POST /api/knowledge-bases/{id}/answer` takes `agent_id`
  and returns `agent_name`.
- **Add an embedding model from the new knowledge base wizard.** When there
  is none, or the chosen one doesn't fit the store, "Add an embedding model"
  creates one in place and selects it.
- **Compare two searches in the Test tab.** "Compare with" runs the same
  question with another search mode, or with re-ranking switched, and shows
  both ranked lists side by side, marking what moved and what only one
  found.
- **Vector store connection form.** Notes from the store are shown as notes,
  not as empty fields. A credential slot is named by its type's display
  name. OpenSearch accepts the CA certificate pasted in as PEM, for a server
  that cannot be handed a file. When adding a knowledge base from an agent,
  a link opens the full wizard in a new tab.
- **Search, then answer, in a workflow.** A Knowledge search step connected
  to a model step (Chat, Agent, Classify, Extract) now hands it one item with
  every passage, rather than one item per passage, unless you chose the
  shape yourself. Each passage in a search step's output carries its number
  (`n`) and where it came from (`citation`: title, link, page), so a prompt
  can label passages `[n]` and a later step can show the source. A new
  gallery template, *Answer questions from your documents*, wires a webhook,
  a Knowledge search and a Chat step together. After installing a template
  whose knowledge base has no storage yet, the install screen asks where it
  should live. The low-level *Search Knowledge* (`tamtree.retrieve`) and
  *Embed* steps are no longer offered when adding a step; workflows that use
  them keep working.
- **A cited source opens on a click, and stays with the answer.** In a chat,
  in Studio and in the widget, clicking an answer's `[1]` opens that source:
  its name (a link when it has one), the snippet, and in Studio a link that
  opens the document at that passage (`/knowledge/{id}?document=…&passage=…`).
  The sources are now kept with the answer, so a chat reopened later, even
  after its run trace has expired, still has them. A turn's output and the
  conversation transcript gain an optional `citations` list (no passage
  text); the Python and TypeScript clients are regenerated.
- **Answer citations no longer send passage text over the run stream.** The
  `citations` event, which the chat widget and `/v1` streams also carry,
  keeps each source's number, title, link, page and snippet. The whole
  passage stays on the run's result for the groundedness check.
- **A knowledge search reads as one in the run trace.** When an agent
  searches its knowledge, the trace row says "Searched Policies for “refund
  time”" and how many passages it found. Opened, it lists each passage's
  citation number, document and score, how the search ran (mode, re-ranking,
  rewritten questions, each stage) and anything that ran short, in the words
  the Test tab uses. This is there whether or not prompt capture is on: it
  holds no passage text. Run events gain an optional `retrieval` field on
  `observe`.
- **A knowledge base shows what uses it.** Its page lists the agents that
  attach it, and the crews and workflows that reach it through one of those
  agents or search it in a step of their own, each a link. Deleting a
  knowledge base that something uses names them, and asks you to type its
  name first. Adds `GET /api/knowledge-bases/{kb_id}/usage`.
- **An Agent step's answer carries its citations.** When an agent in a
  workflow searches its knowledge, the passages are numbered as they are in a
  crew, and the step's output lists the ones the answer cites (`citations`:
  number, passage, document and snippet), so a later step can show or check
  its sources.
- **Knowledge base polish.** Rename a knowledge base and edit its
  description on its page: click the description under the title, or use
  Settings › About. The setup wizard asks for an optional description. Its
  "None of these" choice now undoes what an earlier choice set up, and it asks
  before a choice replaces changes you made in step 5. The wizard also shows
  the name of the chosen connection, and its pipeline step no longer points at
  sections it doesn't have. Discarding settings changes now also resets the
  search filters. "Passages" is the one word for what a document is split
  into.
- **Everywhere a knowledge base is chosen, it says whether it is ready.**
  The agent's knowledge picker, a workflow step's knowledge picker and the
  step's own notice show when a base is a draft, has no storage, is empty, is
  still indexing, has failed documents, or sits on a store that is not
  answering, with a link to the fix. A draft or a base with no storage is
  shown but cannot be chosen. A search that finds nothing because the base is
  empty or still indexing now says so: agents are told "still indexing"
  rather than "no matches".
- **Workflow knowledge steps say what to fix.** A search step pointed at a
  knowledge base that is still a draft, has no store, is restricted, or was
  deleted now fails once with a sentence naming the base and what to do,
  instead of retrying. A store that is down or refuses its credentials is
  reported as such, naming the connection. When a search ran short (no
  embedding model, no re-ranking), the step's output says so in `used` and the
  run shows a warning on the step.
- **See how documents are split before changing it.** Settings › Splitting
  has a preview. Pick an uploaded document, or a sample file, and see the
  pieces the current settings make, with their sizes, headings and pages,
  before anything is indexed or rebuilt. Adds
  `POST /api/knowledge-bases/{kb_id}/split-preview`.
- **The Test tab can do what agents do, and answer.** Turn question rewrites
  off, search in up to five rounds, or pack the results into a token budget.
  "Answer with a model" writes the answer an agent would give from the
  passages found, citing them by number. Recent questions are one click
  away. Settings › Pipeline lets you choose the model question rewrites use.
  Adds `POST /api/knowledge-bases/{kb_id}/answer` (editors).
- **Test questions.** Save the questions a knowledge base should keep
  answering, each with the document that should come back. You can also draft
  some from its own passages and keep the good ones. Run the set to see how
  often that document is the top result and how often it is in the top k.
  Compare against a second configuration, such as keywords only or re-ranking
  off. Only the question and the expected document are stored. Adds migration
  `1796400000` and `…/test-questions` routes.
- **Settings › Vector stores.** One page for every vector-store connection
  in the workspace: its store, whether it is answering (with Check now), which
  knowledge bases keep something in it, and edit and delete. A connection that
  still holds a knowledge base, or the old copy from a store move, cannot be
  deleted, and the page says which knowledge base. It also lists collections
  Tamtree could not remove from a store, still being retried. Ones whose
  connection was deleted can be forgotten once you have removed them yourself.
  The knowledge base page shows whether its store is answering and links here.
  The storage picker hides stores an operator turned off, shows which store
  is chosen, and links here. OpenSearch shows only the credential for the
  chosen authentication mode. Plugin authors: `CredentialRequirement` gains
  `label` and `display_options` (contracts 2.17.0). New:
  `GET /api/vector-store-connections/pending-drops` and
  `DELETE /api/vector-store-connections/pending-drops/{drop_id}`; connections
  carry `used_by` and `pending_drops`.
- **Clearer errors when saving a vector-store connection.** A credential that
  doesn't exist, or one of a type the store doesn't take, is now said plainly;
  it used to read as "a connection with that name already exists". A store
  that rejects a connection's settings is a 422 with the store's reason
  instead of a server error. Searches no longer decrypt the connection's
  credential every time: a connection is reused for a minute, and editing it
  applies at once.
- **Qdrant searches by keyword and hybrid natively.** A Qdrant collection
  built now carries BM25 term weights beside its vectors. Keyword search is
  ranked by Qdrant, and hybrid search fuses meaning and keywords in one call
  instead of an approximate keyword match combined in Tamtree. Knowledge
  bases indexed before this keep working as they did; rebuild one (Rebuild
  index) to give it native keyword and hybrid search.
- **Rebuilding a knowledge base no longer takes it offline.** Re-index
  everything, or saving a new embedding model, store or distance metric on a
  knowledge base that already has documents, now builds a second index beside
  the current one. Search keeps answering from the current index until every
  document is in the new one, and then they swap. Before, the old vectors were
  deleted first, and search returned less until the re-index finished. While
  a rebuild runs, the store holds two copies, and a document added meanwhile
  is searchable once it swaps. You can cancel a rebuild (nothing changes), retry the
  documents that failed, or swap anyway; documents left out of the new index
  are marked Not searchable until re-ingested. Moving a knowledge base to
  another store builds the new index there and deletes the old one only after
  the swap. Settings saved without rebuilding stay pending, and the page says
  so. A vector store plugin without `CollectionLifecycle` (contracts 2.17.0)
  cannot be rebuilt; Tamtree refuses rather than empty the knowledge base.
  New: `GET /api/knowledge-bases/{kb_id}/rebuild/preflight`,
  `POST /api/knowledge-bases/{kb_id}/rebuild`, `…/rebuild/cancel`, and
  `…/rebuild/swap`. `POST …/reindex` now starts a rebuild.
- **Deleting a knowledge base removes its collections.** Its collections in
  your vector store used to be emptied but left behind. Now every collection
  it had is dropped once the knowledge base is gone. If the store is down,
  Tamtree keeps trying every few minutes. Adds migration `1796300000`.
- **A knowledge base's index is versioned, and search checks the model.**
  Groundwork for rebuilding a knowledge base without taking it offline: each
  knowledge base's collection is now recorded as a generation, with the
  embedding model and width that made it. Existing collections keep their
  names. Deleting a document, or erasing someone's data, now removes it from
  every generation. Search now refuses to compare a question embedded by one
  model with passages from another, which used to return unrelated results
  without any error. That happens when the workspace's default embedding model
  or a profile changes under a knowledge base. The error says to re-index, or
  to set the model back. Adds migration `1796200000`.
- **A knowledge base's distance metric is used by the store.** Qdrant and
  OpenSearch used to build every collection for cosine whatever the knowledge
  base chose. New collections are now built with its metric (cosine, dot or
  l2); existing ones keep the metric they were built with. Plugin authors:
  contracts 2.17.0 add the optional `CollectionLifecycle` (`create`, `drop`,
  `count`, `describe`) with `testing.CollectionLifecycleContract`, and
  `ensure_collection` should no longer recreate even an empty collection of
  another width. A store without `CollectionLifecycle` keeps working, but
  safe rebuilds (coming next) will need it.
- **Uploaded files are kept while their document exists.** Tamtree used to
  delete an uploaded file once it was indexed (after 24 hours in Assets), so
  changing a knowledge base's embedding model or splitting meant uploading
  every file again. Now the file stays in Tamtree's file storage for as long
  as the document does, and re-indexing reads it from there. Deleting the
  document, the knowledge base, or a person's data with the privacy erase
  removes it. Pages fetched from a website are still not kept: they are
  fetched again. Documents indexed before this release whose files are gone
  show a "Re-upload missing files" button that takes them all at once,
  matched by file name.

### Fixed

- **A rebuild no longer waits forever on a document it can't read again.**
  On the default `file://` object store, a kept upload, pasted text included,
  was wrongly treated as missing, so a rebuild skipped it and then waited for
  it: the banner sat at "3 of 4 documents" for good. The original is now found
  and read again. A document that really can't be read again is marked as
  needing a re-upload, so the rebuild can offer to switch over without it. To
  unstick a rebuild that is already stuck, cancel it and start it again.
- **Knowledge settings say why they won't save.** An out-of-range value used to
  grey out Save with no message, and the splitting fields gave none at all. Each
  field now shows its valid range and an error, and the save bar names the
  field, with a **Fix it** link that takes you there. "Words per piece" is now
  **Piece size (tokens)**, which is what the number always was.
- **Saving a splitting or pipeline change offers to apply it to existing
  documents.** These changes only reach a document when it is read again, so
  re-testing after a save showed the same results. The save bar now offers
  **Apply to all N**, which rebuilds the index. Choosing **Rebuild index** with
  unsaved changes saves them first, instead of rebuilding the old settings.
- **Search highlights mark whole words.** Highlights no longer split a word
  ("holiday s"). Short words like "do" or "I" are no longer marked, which used
  to light them up inside other words ("doctor's").
- **Answer previews read as text.** A model's markdown (`**bold**`, lists) is
  shown formatted, and citation excerpts no longer start with raw `##` markers.
- **Pasted text keeps its heading as its title.** Text pasted without a file
  name, starting with a markdown heading, is now stored as markdown. It is
  titled after its heading and split at its sections, where before every paste
  was listed as "pasted.txt".
- **A document's name in the list looks clickable**, and the file name under it
  opens the document too.
- **Testing a knowledge base tells you when nothing answers the question.**
  Results used to show "% of top", which scored every first result as perfect,
  even a passage that had nothing to do with the question. A search now leads
  with a verdict: **Strong match**, or **No strong match**, with the reason.
  The verdict comes from how close the closest passage is in meaning (against
  a threshold measured for the embedding model; `nomic-embed-text` for now)
  and from how many of the question's words the top passage uses. A test
  question whose expected document comes back only by a weak match now counts
  as a miss. The raw score is in **Show why each result matched**. API: the
  knowledge search response (`/api` and `/v1`) gains an optional `match`
  object, and a test run's results gain `match`; the generated Python and
  TypeScript clients include them. Both are additions; nothing is removed.
- **The knowledge Test tab opens with only the controls you need.** Search mode
  and Results stay in view. Everything else, including "Also search", is under
  **More tuning**, which shows how many of its settings this test has changed.
- **Knowledge base settings are shorter and in a clearer order.** The Settings
  tab leads with **About** and **Search**, which now also holds question
  rewrites, the combined-search weight and the "only answer for people allowed"
  switch. **Preparation** (parsing, splitting with its preview, enrichment and
  Prepare content) and **Storage & embedding** are folded, each with a one-line
  summary of what it's set to. The separate Pipeline and Splitting cards are
  gone, so nothing is said twice. **Sync** shows only when something can be
  re-read. The relevance floor moved to **Advanced settings**. The save bar
  names these sections, and **Fix it** opens a folded one.
- **The new knowledge base wizard no longer locks the obvious choice.** In
  "What is this knowledge for?", **Policies and contracts** and **Reports and
  research** work on any install now, and say what extension would make them
  better. Choices that can't work without an extension (scanned documents,
  provider-backed knowledge) are folded under **With an extension**.
  **Something else** and **None of these** are now one choice, **Start from the
  defaults**.
- **Set the piece size while creating a knowledge base.** Step 5 shows how
  documents are split, with piece size and overlap, where it used to say to
  tune them on the Settings tab afterwards. It now covers only how documents
  are prepared; question rewrites and the combined-search weight are set under
  Settings.
- **The new knowledge base wizard asks for the embedding model with the store.**
  Step 3 shows which model makes the vectors next to where they're kept, instead
  of choosing one in a folded section of step 5. The wizard has a single Finish
  button at the end of step 5, and its header shows how many steps are done.
- **An unreachable OpenSearch store now says so instead of failing with a
  server error.** Searching a knowledge base whose OpenSearch cluster was down
  showed "Internal Server Error", and the store still read as answering. The
  search now reports that the store can't be reached, the knowledge base header
  and Settings › Vector stores show it as not answering, and OpenSearch
  connections report their health like Qdrant ones. In the vector store list,
  a connection with no recent failures now reads "No recent errors" rather than
  "Answering", since nothing has checked it. A store that does not report its
  health reads "Store health not reported" rather than answering.
- **Attached collections only show the settings that apply to them.** An
  attached knowledge base no longer offers the ingest pipeline, sync, content
  preparation, search mode, keyword balance, surrounding text or distance
  metric, none of which it uses: it is searched by meaning only. Its header and
  side panel show the collection's points rather than "0 documents · Nothing
  indexed yet", and the search notice says the collection (not the store) is
  searched by meaning only. Nested payload fields read as `key: value` pairs
  instead of `[object Object]`.
- **Attach a collection no longer offers Tamtree's own collections.** Qdrant and
  OpenSearch listed the collections behind your managed knowledge bases;
  attaching one would read it twice. Fields already mapped as the text, title,
  link or document are no longer offered again as metadata, and a connection
  with nothing to attach says so. Plugin authors: the shared vector-store
  contract suite now checks that `list_collections` leaves out the adapter's
  own collections.
- **Testing a knowledge base is clearer.** "Compare with" offers only ways that
  differ from how the knowledge base already searches. The percentage beside a
  result reads "% of top", because it is relative to the best result in that
  search, not a measure of relevance. A knowledge base with no documents says
  so up front instead of running an empty search, and the tuning panel no
  longer repeats "From this knowledge base" under every field.
- **Adding documents fits the page.** The add-documents form no longer spills
  past its section into the side panel, its button counts the files chosen
  ("Add 2 documents"), and while it is open the header button reads "Cancel
  adding" (it closes the form and drops the files chosen).
- **Passages read as text, not markdown.** Search results, the document panel
  and an attached collection's points show a section heading as a bold line
  instead of `## Carry-over`. The document panel names stored fields in words
  ("File type", "Section") instead of `mime_type` and `headings_path`. "Also
  search" and the storage picker get a box to find a knowledge base or
  connection once there are more than a handful, and the test panel's labels
  share one style.
- **Page headers take less of a phone screen.** On a narrow screen the title
  now gets the whole row (at 20px) and the actions wrap underneath, instead of
  squeezing a long name into a few words per line.
- **Knowledge bases of uploads no longer read as never synced.** "Never synced"
  and "Sync now" appear only where there is something to re-fetch (a web page,
  a crawl, a service) or a sync schedule; uploads have no origin to re-read.

- **Crews keep their knowledge when you change their tools or brief.** A crew
  lead or member based on an agent with knowledge bases stopped searching them,
  silently, as soon as the crew replaced the agent's tools (including "no
  tools") or its instructions. It now always searches its agent's knowledge
  bases and cites them, whatever the crew overrides.
- **Re-indexing a document no longer takes it out of search while it runs.**
  On Qdrant and OpenSearch, the new version is written first and the old one
  removed after, so search keeps answering from the old version until the new
  one is in place, and a failed re-index leaves the old one. Large documents
  are written to the store in batches. Embedding spend is now recorded for
  every pass, not just a document's first ingest, so re-indexes and retries
  show in usage and budgets. Plugin authors: a vector store can implement the
  new optional `DocumentPrunable` (contracts 2.16.0) to get this.
- **Uploads are checked before they are stored.** A file Tamtree can't read
  (an image, a spreadsheet, an archive, a file named `.pdf` that isn't one) is
  refused straight away, with the list of supported types, instead of being
  indexed as unreadable characters; a file over 25 MB is refused too. Word
  (`.docx`) is now accepted by the upload box, which had left it out although
  it was always readable. Uploading a file the knowledge base already holds
  asks whether to replace the existing document or keep both. Adding several
  files reports each one that failed and why. A PDF that indexes no text now
  says it looks scanned, instead of showing as Ready with nothing in it. New
  endpoint: `GET /api/knowledge-bases/document-types`.
- **A website or folder you add is indexed all the way through.** The pages a
  crawl finds (and the files a folder holds) used to stay at Queued until a
  scheduled sync, which a knowledge base set to manual sync never runs, or
  until you pressed Sync. They now start as soon as the crawl finishes, and the
  crawl's row shows how far it has got ("12 of 25 pages indexed").
- **Documents no longer get stuck at Queued or Processing.** A sweep every
  five minutes starts again any document left waiting with nothing working on
  it (an ingest that failed to start, a worker that stopped mid-document).
  When the indexing worker isn't running, the knowledge base page says so, and
  a document that has waited a while shows "Queued for 4 min" instead of a
  bare "Queued". New endpoint: `GET /api/knowledge-bases/indexing-health`.
- **One ingest per document.** Clicking Re-ingest twice, or a scheduled sync
  arriving while a document is being indexed, used to start two ingests that
  raced each other. Now a document has one ingest at a time; asking again while
  it runs reads the document once more when the current pass ends. Deleting a
  crawled site's top document now also deletes the vectors of every page found
  under it, and deleting a document while it is being indexed stops that ingest
  and leaves nothing behind in the vector store.
- **A document that fails to index says why.** Most indexing failures used to
  show "An internal error occurred while running this workflow". The
  document's error now names the problem and the fix: the knowledge base was
  indexed with another embedding model, the document is too large for its
  split setting, the vector store refused the connection's credentials or
  didn't answer, the embedding provider refused the key or is rate-limiting,
  the embedding model or source type is missing, or an uploaded file is no
  longer stored. A failure on our side still says so, with a reference for
  support, and never talks about "workflows".
- **Indexing one document no longer wipes a knowledge base.** When a
  knowledge base's embedding model had changed, indexing a single new document
  dropped the whole collection in Qdrant or OpenSearch, and every other
  document's vectors with it. Now that document fails with "This knowledge base
  was indexed with another embedding model … Re-index all documents to switch
  models", and nothing else is touched. **Re-index everything** asks first,
  says how many documents can't be read again (uploads whose file is gone,
  documents a workflow wrote), and clears the store before rebuilding, so a
  model switch still works. Moving a knowledge base to another store also asks
  first, and the settings now say what saving really does. Plugin authors: a
  vector store's `ensure_collection` should raise the new
  `CollectionWidthError` rather than drop a populated collection (contracts
  2.16.0).
- **Keyword search on Qdrant knowledge bases finds the best matches.** It used
  to rank whichever chunks happened to come first, and common words like
  "the" made nearly every chunk a match. Common words are now ignored and
  matches are ranked by how rare the words they share with the question are.
  Hybrid search on Qdrant improves with it.
- **Queued chat messages expire fairly.** One workspace with many expired
  queued messages could keep others' from ever expiring.
- **The pending app build limit holds** when two apps are published at the
  same moment.
- **Stored tool results no longer pile up.** Idempotent tool calls keep their
  result for a while so a retry is not run twice; expired ones were ignored
  but never deleted. The daily maintenance job now deletes them (up to 50,000
  a day, so a large backlog clears over a few days).
- **Releasing an App Runtime always sticks.** A release made while the
  runtime's health check was running could be overwritten, leaving the pod
  running (and billed) and code steps allowed again. Asking for a runtime again
  while the old one was being removed could also lose the new request. Both now
  hold: the health check never overwrites a change made while it ran.
- **Two people saving the same agent no longer undo each other.** Saving an
  agent whose form was loaded before someone else's save is now refused with a
  message asking you to reload, instead of silently reverting their change
  (including tool autonomy settings). Overlapping saves of agents, skills,
  personas and policies, from the Studio, Git sync or a template install, no
  longer fail with a server error. API clients can send `expected_version` on
  `PATCH /api/agents/{id}` to get the same protection.

### Changed

- **Faster run lists, agents page, widget and flow deletes on large
  databases.** The Runs page now loads a page in milliseconds however much
  history a workspace has (it could take seconds for a workspace whose runs
  were all old). The Agents page's spend figures read each workflow version
  once instead of once per run. Opening a chat widget, the End users page,
  and deleting a workflow no longer scan the whole conversations or runs table.
  The upgrade adds six indexes, built without blocking writes; on a large
  database the migration step takes correspondingly longer.
- **Less work per workflow step.** A step no longer downloads every earlier
  step's output unless it uses `$node(...)`, and the worker no longer re-reads
  the published workflow or re-parses your custom nodes for every step. Long
  workflows run noticeably faster, especially with S3 or MinIO storage.
- **The Studio opens faster.** Each page now loads its own code when you first
  open it, so the sign-in page and the lists no longer download the workflow
  editor first. The first download is about a fifth of what it was.
- **Run lists poll less.** A runs list still refreshes every 2 seconds while a
  run on it is going, but more slowly the further you scroll, and not at all
  once nothing on it has changed for 5 minutes (a run stuck in `running` used
  to keep it polling forever). Any new data starts it again.
- **Smoother dragging on large workflows.** Moving a step no longer re-saves
  the whole workflow on every frame of the drag, only once you let go.
- **Faster document ingestion.** A large document's embeddings are requested
  four batches at a time instead of one after another.
- **Chat messages no longer hold the database while a turn starts.** Starting
  a chat turn waits on the workflow engine, and that wait used to keep a
  database connection busy; with a backlogged worker, a burst of chat messages
  could slow every other request. Nothing changes in how messages are answered.
- **Run streams stay open while a run waits.** A run paused on a Wait step or
  an approval sends nothing for a long time, and proxies close idle
  connections, so the page kept reconnecting. The stream now sends a keepalive
  comment every 15 seconds. The run event stream's Redis connections are also
  capped per API process: `TAMTREE_REDIS_MAX_CONNECTIONS` (default 500), with
  `TAMTREE_REDIS_POOL_TIMEOUT_S` (default 5) as the wait for a free one.
- **Sortable Workflows and Agents tables.** Click a column header to sort by
  it, and click again to reverse. The Sort control beside the view toggle now
  has a direction button and offers the same columns, so the card view sorts the
  same way. Empty values, such as a workflow that has never run, always sort
  last.
- **Workflows and Agents lists keep their state in the URL.** Search, filters,
  tab, sort and page survive a reload and the Back button, and a copied link
  opens the list the way you see it. Each list also remembers the last sort you
  chose.
- **Every list sorts from its column headers, and keeps its state in the URL.**
  Credentials, Evaluations, Skills, Knowledge, Tools & MCP, Model collections,
  Templates, Models, Personas and Widgets now work like Workflows and Agents:
  click a header to sort, click again to reverse, and the Sort control has a
  direction button. Search, filters, tab, sort and page survive a reload and can
  be shared as a link. On Credentials and Evaluations, a header used to re-sort
  only the page on screen. It now sorts the whole list.
- **Sorting Runs covers every run, not only the ones loaded.** Sorting by Cost
  or Duration used to rank only the pages already on screen. The server now
  sorts the whole list, and "Load more" continues in that order. Runs still in
  progress sort last. The sort is in the URL (`?sort=-cost`). With the time
  range set to "Any time", sorting by cost or duration covers the last 30 days.
  Pick a longer range to sort more. The runs API (`GET /api/runs`,
  `GET /api/runs/grouped`) takes the same order as an `order` parameter.

## [0.1.0] - unreleased

First public release of the Tamtree community edition: an agent-first workflow
orchestrator you can self-host.

### Added

- **Agents and crews.** Agents with their own instructions, model, tools,
  skills, knowledge and policies, plus crews: a lead agent that delegates to
  named member agents, running parallel delegations concurrently. Per-end-user
  memory carries what an agent learns about a user from one conversation to
  the next.
- **Workflows.** A node canvas of triggers, connectors, control flow, Code
  (Python and JavaScript) and a durable Wait timer, executed on Temporal for
  durable, exactly-once runs. Steps reference earlier data as inline pills, and
  AI steps pick a model from one grouped list. A failed Code step points at the
  line that broke.
- **Step Workbench.** Open a step beside its input and output, **Test step**
  on its own, or **Continue from here** through the rest of the workflow.
  Steps that send, charge or post dry-run during tests unless you allow them.
  Saved test cases carry mocks and checks and can run against the draft.
- **Versions and promotion.** Publishing makes an immutable version with a
  diff view and rollback. **Export** and **Import workflow** move a tested
  workflow between instances, and a re-import updates the existing workflow
  instead of copying it, keeping its triggers, webhook URL and run history.
- **Triggers.** Webhooks (sender verification, idempotency header, sandboxed
  replies), schedules (overlap, catch-up and jitter policies), polling of any
  JSON endpoint with a durable cursor, and Digest, which collects items from
  many runs and acts on them once. Webhook and poll triggers can filter events
  before a run starts. Each trigger shows its last fire, counts and next check.
- **Models.** LiteLLM over 100+ API and local providers, with per-workspace
  model profiles, smart-routing tiers and fallback. AWS Bedrock signs in with
  access keys or an AWS role.
- **Tools and MCP.** Register external MCP servers by URL, review and approve
  their tools, and catch a server that changes a tool after approval. Published
  workflows are exposed as MCP tools.
- **Knowledge bases.** Tenant-isolated retrieval with hybrid keyword and
  meaning search on pgvector by default, Qdrant as an optional extra
  (`tamtree-server[qdrant]`), your own OpenSearch cluster per workspace
  (`tamtree-server[opensearch]`), or your own knowledge service over HTTP.
- **Skills.** A listing and editor with version history and restore. Draft or
  refine a skill with AI, import one from Git (including private repositories
  through a stored credential), a file or a paste, and get an alert when an
  imported skill's repository moves. Every version passes a safety scan that
  explains its findings.
- **Guardrails and evals.** Inline and async guardrails, evaluation suites,
  and a promotion gate that blocks publishing a version that scores below its
  threshold.
- **Governance.** Workspace policies, an append-only audit log, and a
  credential store (API key, basic, bearer, OAuth2 with serialized refresh)
  whose types guide you through their setup step by step.
- **AWS.** One *AWS role* connection, made from a CloudFormation template, for
  Lambda functions, Bedrock models, S3 buckets, or all three, so no access keys
  are stored. S3 steps get, put and list objects and create signed URLs.
- **Cloud Functions.** Call your own functions with attachments in and out,
  a *Check first* mode, function-reported error codes and "don't retry", and
  input and output shapes the function describes itself.
- **Social video upload** (`tamtree-server[social]`). Upload a rendered video
  to YouTube Shorts, Facebook Reels, Instagram Reels and TikTok with your own
  platform apps.
- **Embeddable chat widget.** A dependency-free widget under 50 kB gzipped,
  with origin allow-listing, token authentication, streaming and file upload.
- **Public API.** A versioned `/v1` API with scoped API keys, per-key
  concurrency and budget limits, and an SSE run stream, plus generated clients.
- **Workspaces.** Per-workspace row-level isolation, concurrent-run quotas, a
  monthly budget kill-switch, and Git-based configuration sync
  (`tamtree pull`, `push`, `diff`).
- **Self-hosting.** A production Docker image, a `tamtree all` supervisor, a
  Docker Compose stack with profiles, and a Helm chart (a Deployment per role,
  KEDA worker autoscaling, bundled or external infrastructure, S3 object
  storage for multiple nodes).
- **Extending Tamtree.** The plugin SDK (`CONTRACTS_VERSION` 2.15.0),
  `tamtree new plugin` and `tamtree new extension` scaffolds, `tamtree plugin
  test`, a per-protocol interface reference, and build-time installation of
  third-party plugins.

### Security

Secure defaults in this release:

- Sign-up closes after the first account unless `TAMTREE_ALLOW_OPEN_SIGNUP` is
  set, and changing the instance's plugin set needs an instance operator.
- In runs started from outside (webhooks, forms, polled inboxes, chat with an
  end user), agent tools with side effects wait for approval. After an agent
  reads untrusted content, sending data to an address it chose waits for
  approval too. `allow_autonomous` opts a single tool out.
- Webhook replies are served sandboxed, and webhooks can be served from a host
  of their own (`TAMTREE_WEBHOOK_PUBLIC_URL`).
- The API and webhook processes run without the schema owner's database
  credentials.
- Secure deployments use a `__Host-` session cookie.
- A Python Code step with network access connects only to addresses that
  passed the private-address check.
- Bundled data services in Compose listen on `127.0.0.1` only, and the
  production overlay requires `POSTGRES_PASSWORD`.

### Deprecated

- A Cloud Function reply's files under `json._files`. Read them as attachments
  (`$binary.<name>`) instead; `json._files` will be removed in a later minor
  release.

### Known limitations

- LLM spend by crew members inside subagents is not metered separately yet.
  Budgets and per-key quotas count the lead agent's spend.
- OpenSearch Serverless is not supported yet.
- Form and button widgets, template import/export pipelines and online
  quality sampling are planned for a later release.

[Unreleased]: https://github.com/tamtree-ai/tamtree/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/tamtree-ai/tamtree/releases/tag/v0.1.0

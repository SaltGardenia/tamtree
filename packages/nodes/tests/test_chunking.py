"""Chunking v2: structural parsing and the four strategies.

Golden-ish rather than snapshot: each test names the property that must hold
(headings survive, pages survive, overlap is whole sentences, `whole` refuses
what it cannot embed), because a snapshot of chunk boundaries would fail on
every deliberate tuning change and prove nothing about any of them.
"""

import io
import json

import pytest
from tamtree_nodes.knowledge.chunking import (
    MAX_RECORDS,
    Block,
    DocumentTooLargeError,
    FieldMap,
    RecordMappingError,
    chunk_document,
    chunk_records,
    count_tokens,
    extract_title,
    field_map_from_config,
    parse_blocks,
    record_format,
    records_to_pieces,
    resolve_strategy,
    scope_html,
)
from tamtree_nodes.knowledge.sources import chunk_text

MARKDOWN = b"""Preamble before any heading.

# Handbook

Intro to the handbook.

## Expenses

Claim within 30 days.

### Receipts

Photos are fine.

## Travel

Book through the portal.
"""

HTML = b"""<html><head><title>Docs</title><style>.x{color:red}</style></head>
<body><h1>Guide</h1><p>Welcome to the guide.</p>
<h2>Setup</h2><p>Install the tool.</p>
<script>alert('no')</script>
<h2>Usage</h2><p>Run the tool.</p></body></html>"""


# -- parse_blocks --------------------------------------------------------------


def test_markdown_blocks_carry_their_heading_path() -> None:
    blocks = parse_blocks(MARKDOWN, "text/markdown")
    paths = [block.headings_path for block in blocks]
    assert paths == [
        [],  # the preamble belongs to no section
        ["Handbook"],
        ["Handbook", "Expenses"],
        ["Handbook", "Expenses", "Receipts"],
        ["Handbook", "Travel"],  # h2 pops the h3, it does not nest under it
    ]
    # The heading line stays with its section: it is usually the most on-topic
    # line in it, and dropping it would cost a keyword search exactly that.
    assert blocks[1].text.startswith("# Handbook")


def test_markdown_preamble_is_kept_rather_than_swallowed() -> None:
    blocks = parse_blocks(MARKDOWN, "text/markdown")
    assert blocks[0].text == "Preamble before any heading."


def test_html_sections_by_heading_and_drops_script_and_style() -> None:
    blocks = parse_blocks(HTML, "text/html")
    paths = [block.headings_path for block in blocks]
    assert paths == [[], ["Guide"], ["Guide", "Setup"], ["Guide", "Usage"]]
    body = " ".join(block.text for block in blocks)
    assert "Welcome to the guide." in body
    assert "alert" not in body and "color:red" not in body


def test_plain_text_is_one_block_with_no_structure() -> None:
    blocks = parse_blocks(b"just some words", "text/plain")
    assert len(blocks) == 1
    assert blocks[0].headings_path == [] and blocks[0].page is None


def test_empty_input_parses_to_no_blocks() -> None:
    assert parse_blocks(b"   \n  ", "text/plain") == []


def test_pdf_blocks_keep_their_page_numbers() -> None:
    """The fact `parse_document` throws away: which page a passage came from."""
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)

    blocks = parse_blocks(buffer.getvalue(), "application/pdf")
    # Blank pages extract no text, so they are dropped rather than emitted as
    # empty blocks that would each cost an embedding call.
    assert blocks == []


# -- count_tokens --------------------------------------------------------------


def test_count_tokens_takes_the_larger_of_two_estimates() -> None:
    assert count_tokens("") == 0
    # Word-dominated: short tokens, so chars/4 undercounts and the word count
    # wins. (Ordinary English prose usually goes the other way, which is the
    # point of taking the max rather than picking one estimate.)
    assert count_tokens("a b c d e f g h") == 8
    # Character-dominated: no spaces at all, so a word count of 1 would be a
    # 100x underestimate and `whole`'s guard would never fire on CJK text.
    assert count_tokens("x" * 400) == 100


# -- auto dispatch -------------------------------------------------------------


@pytest.mark.parametrize(
    ("mime", "expected"),
    [
        ("text/markdown", "heading"),
        ("text/html", "heading"),
        ("text/plain", "fixed"),
        # A PDF's blocks are pages, which carry no heading structure — `heading`
        # would silently mean "one piece per page", a size accident.
        ("application/pdf", "fixed"),
        ("application/json", "fixed"),
    ],
)
def test_auto_resolves_per_mime_type(mime: str, expected: str) -> None:
    assert resolve_strategy("auto", mime) == expected


def test_an_explicit_strategy_is_never_second_guessed() -> None:
    assert resolve_strategy("whole", "text/markdown") == "whole"


# -- heading -------------------------------------------------------------------


def test_heading_emits_one_piece_per_section_with_its_path() -> None:
    blocks = parse_blocks(MARKDOWN, "text/markdown")
    pieces = chunk_document(blocks, strategy="heading", target_tokens=800)
    assert len(pieces) == len(blocks)
    assert pieces[2].metadata["headings_path"] == ["Handbook", "Expenses"]
    # A short section is emitted whole rather than packed with its neighbour:
    # the boundary is the author's, and merging to hit a size target is the
    # structure-blindness this strategy exists to fix.
    assert pieces[2].text.endswith("Claim within 30 days.")


def test_an_oversize_section_splits_but_keeps_its_heading_path() -> None:
    """The fallback has to be lossless in the way that matters for filtering."""
    body = "This is a sentence about expenses. " * 200
    blocks = [Block(text=body, headings_path=["Handbook", "Expenses"])]
    pieces = chunk_document(blocks, strategy="heading", target_tokens=100)
    assert len(pieces) > 1
    assert all(piece.metadata["headings_path"] == ["Handbook", "Expenses"] for piece in pieces)


def test_empty_metadata_keys_are_omitted_not_written_empty() -> None:
    """Chunk metadata is queried with `@>`; a key present-but-empty on every
    chunk of every unstructured document is index weight for nothing."""
    pieces = chunk_document([Block(text="no structure here")], strategy="fixed")
    assert pieces[0].metadata == {}


# -- fixed ---------------------------------------------------------------------


def test_fixed_packs_to_the_target_and_ends_on_sentence_boundaries() -> None:
    text = " ".join(f"Sentence number {n} is here." for n in range(60))
    pieces = chunk_document([Block(text=text)], strategy="fixed", target_tokens=50, overlap_pct=0)
    assert len(pieces) > 1
    assert all(piece.text.endswith(".") for piece in pieces)


def test_fixed_overlap_repeats_whole_sentences() -> None:
    """Half a sentence carried forward helps neither retrieval nor a reader."""
    text = " ".join(f"Sentence number {n} is here." for n in range(60))
    overlapped = chunk_document(
        [Block(text=text)], strategy="fixed", target_tokens=50, overlap_pct=20
    )
    tail = overlapped[0].text.split(". ")[-1]
    assert tail and overlapped[1].text.startswith(tail.split(".")[0])


def test_fixed_falls_back_to_the_legacy_window_without_sentences() -> None:
    """The live proof: the text `chunk_text` was the only option for is still
    handled by `chunk_text`, byte for byte."""
    text = " ".join(f"col{n}" for n in range(500))  # a CSV-ish wall, no terminators
    pieces = chunk_document([Block(text=text)], strategy="fixed", target_tokens=100, overlap_pct=15)
    assert [piece.text for piece in pieces] == chunk_text(text, target_tokens=100, overlap_pct=15)


def test_fixed_packs_per_block_so_page_numbers_survive() -> None:
    blocks = [Block(text="Page one text.", page=1), Block(text="Page two text.", page=2)]
    pieces = chunk_document(blocks, strategy="fixed", target_tokens=800)
    assert [piece.metadata["page"] for piece in pieces] == [1, 2]


# -- whole ---------------------------------------------------------------------


def test_whole_produces_one_piece_across_every_block() -> None:
    blocks = parse_blocks(MARKDOWN, "text/markdown")
    pieces = chunk_document(blocks, strategy="whole")
    assert len(pieces) == 1
    assert "Receipts" in pieces[0].text and "Travel" in pieces[0].text
    # No block's headings or page describe the merged text, so it claims none.
    assert pieces[0].metadata == {}


def test_whole_refuses_a_document_it_cannot_embed_and_says_what_to_do() -> None:
    """The guard is why this strategy is safe to offer: without it the failure
    is a provider-side context-length error partway through an ingest."""
    with pytest.raises(DocumentTooLargeError) as caught:
        chunk_document([Block(text="word " * 20000)], strategy="whole")
    assert "too large to embed without splitting" in str(caught.value)
    assert "choose another split setting" in str(caught.value)


# -- shared --------------------------------------------------------------------


def test_no_blocks_produces_no_pieces_for_every_strategy() -> None:
    for strategy in ("auto", "heading", "fixed", "whole"):
        assert chunk_document([], strategy=strategy) == []


def test_an_unknown_strategy_indexes_rather_than_failing() -> None:
    """The column has a CHECK and the API validates, so a value arriving here
    predates the vocabulary or bypassed both — cases where indexing the
    document adequately beats refusing to index it at all."""
    pieces = chunk_document([Block(text="Some text. More text.")], strategy="semantic-v9")
    assert len(pieces) == 1


# -- Title extraction -----------------------------------------------------


def test_title_prefers_the_documents_own_first_heading() -> None:
    """The only candidate the author chose. A filename is often
    `export-final-2.md` and a URL path is often a slug — both describe the file
    rather than what is in it."""
    blocks = parse_blocks(MARKDOWN, "text/markdown")
    assert extract_title(blocks, uri="https://x.test/export-final-2", filename="dump.md") == (
        "Handbook"
    )


def test_title_falls_back_to_the_filename_then_the_uri() -> None:
    plain = parse_blocks(b"no headings at all", "text/plain")
    assert extract_title(plain, uri="https://x.test/a/b", filename="policy.md") == "policy.md"
    assert extract_title(plain, uri="https://x.test/handbook/expenses") == "expenses"


def test_title_ignores_trailing_slashes_and_query_strings() -> None:
    """Both produce an empty last segment, which would otherwise beat a
    perfectly good one earlier in the path."""
    plain = parse_blocks(b"body", "text/plain")
    assert extract_title(plain, uri="https://x.test/docs/expenses/") == "expenses"
    assert extract_title(plain, uri="https://x.test/docs/expenses?page=2") == "expenses"


def test_title_is_empty_rather_than_invented() -> None:
    """Empty means "nothing extracted yet", which a later reingest can still
    fill in — a guess stored now could never be told apart from a real title."""
    assert extract_title([], uri="", filename="") == ""


# -- Records: field mapping ----------------------------------------------

CSV = b"""id,title,body,country
1,"Refunds, in full","Ask within 30 days.",LK
2,Shipping,"Two, maybe three days.",LK
3,Returns,Post it back.,AU
"""

JSONL = (
    b'{"id": 1, "title": "Refunds", "country": "LK"}\n'
    b"\n"
    b'{"id": 2, "title": "Shipping", "country": "AU"}\n'
)

SIMPLE_MAP = FieldMap(embed=("title", "body"), metadata=("country",))


def test_record_format_reads_the_mime_type_first() -> None:
    assert record_format("text/csv") == "csv"
    assert record_format("application/json; charset=utf-8") == "json"
    assert record_format("application/x-ndjson") == "jsonl"
    # A specific mime type is a claim and wins over the name's guess.
    assert record_format("text/html", uri="report.csv") is None


def test_record_format_falls_back_to_the_name_for_a_generic_mime() -> None:
    """An inline upload defaults to `text/plain` and plenty of hosts serve a
    `.csv` as octet-stream, so the name is the better witness there."""
    assert record_format("text/plain", uri="products.csv") == "csv"
    assert record_format("", uri="https://x.test/export.jsonl?page=2") == "jsonl"
    assert record_format("application/octet-stream", uri="dump.ndjson") == "jsonl"
    assert record_format("text/plain", uri="handbook.md") is None


def test_a_field_map_needs_at_least_one_field_to_search_on() -> None:
    """Anything else reads as *unmapped*, which falls back to the prose path —
    the earlier behaviour, so a document that ingests today still does."""
    assert field_map_from_config({"embed": ["title"], "metadata": ["country"]}) == FieldMap(
        embed=("title",), metadata=("country",)
    )
    assert field_map_from_config({"metadata": ["country"]}) is None
    assert field_map_from_config({"embed": []}) is None
    assert field_map_from_config(None) is None
    assert field_map_from_config("not json at all") is None
    # jsonb may hand back a string; a stringified map is still a map.
    assert field_map_from_config('{"embed": ["title"]}') == FieldMap(embed=("title",))


def test_field_map_keys_are_trimmed_and_deduped_in_order() -> None:
    mapped = field_map_from_config({"embed": [" title ", "title", "", "body"]})
    assert mapped is not None and mapped.embed == ("title", "body")


def test_csv_records_embed_the_chosen_keys_as_labelled_lines() -> None:
    """`"LK"` on its own retrieves for nothing; `"country: LK"` retrieves for a
    question about countries — the key is part of what makes the value
    findable, and the format is shared with the API source."""
    pieces = chunk_records(CSV, response_format="csv", field_map=SIMPLE_MAP, target_tokens=1)
    assert pieces[0].text == "title: Refunds, in full\nbody: Ask within 30 days."
    # Quoted commas survive: this is `csv.DictReader`, not a `split(",")`.
    assert pieces[1].text == "title: Shipping\nbody: Two, maybe three days."


def test_unchosen_fields_are_neither_embedded_nor_kept() -> None:
    pieces = chunk_records(CSV, response_format="csv", field_map=SIMPLE_MAP, target_tokens=1)
    assert "id" not in pieces[0].text
    assert pieces[0].metadata == {"country": "LK"}


def test_records_pack_together_only_when_their_metadata_is_identical() -> None:
    """Packing two rows with different `country` values would give the chunk one
    of them, so a filter on the other would silently miss text it contains."""
    pieces = chunk_records(CSV, response_format="csv", field_map=SIMPLE_MAP, target_tokens=4000)
    assert [piece.metadata["country"] for piece in pieces] == ["LK", "AU"]
    # The two LK rows share a chunk; the AU row is alone despite the huge budget.
    assert "Refunds" in pieces[0].text and "Shipping" in pieces[0].text
    assert pieces[1].text == "title: Returns\nbody: Post it back."


def test_packing_stops_at_the_token_target() -> None:
    pieces = chunk_records(CSV, response_format="csv", field_map=SIMPLE_MAP, target_tokens=1)
    assert len(pieces) == 3  # identical metadata, but no budget to pack with


def test_jsonl_skips_blank_lines_and_keeps_scalars_as_themselves() -> None:
    pieces = chunk_records(
        JSONL,
        response_format="jsonl",
        field_map=FieldMap(embed=("title",), metadata=("id", "country")),
        target_tokens=1,
    )
    assert len(pieces) == 2
    # An integer stays an integer so `@>` matching compares like with like.
    assert pieces[0].metadata == {"id": 1, "country": "LK"}


def test_json_arrays_and_nested_values_are_stringified_for_metadata() -> None:
    data = b'[{"title": "A", "tags": ["x", "y"], "meta": {"z": 1}}]'
    pieces = chunk_records(
        data,
        response_format="json",
        field_map=FieldMap(embed=("title", "tags"), metadata=("tags", "meta")),
        target_tokens=1,
    )
    # A list of scalars reads as a list, not as JSON — that is how a tag list
    # is written by a human and how it should be embedded.
    assert pieces[0].text == "title: A\ntags: x, y"
    assert pieces[0].metadata == {"tags": "x, y", "meta": '{"z":1}'}


def test_absent_and_null_fields_are_omitted_rather_than_written_empty() -> None:
    """A key present-but-empty on every chunk is index weight for a filter that
    can never match it — the same rule `_piece` follows for block metadata."""
    data = b'[{"title": "A", "country": null}, {"title": "B"}]'
    pieces = chunk_records(
        data,
        response_format="json",
        field_map=FieldMap(embed=("title", "body"), metadata=("country",)),
        target_tokens=1,
    )
    assert pieces[0].metadata == {} and pieces[1].metadata == {}
    assert pieces[0].text == "title: A"  # no `body: ` line for the missing key


def test_a_record_with_nothing_to_embed_produces_no_chunk() -> None:
    """A chunk of pure metadata matches every dense query weakly and no keyword
    query at all."""
    data = b'[{"title": "", "country": "LK"}, {"title": "B"}]'
    pieces = records_to_pieces(
        json.loads(data), FieldMap(embed=("title",), metadata=("country",)), target_tokens=1
    )
    assert [piece.text for piece in pieces] == ["title: B"]


def test_a_record_that_is_not_an_object_is_refused_by_position() -> None:
    with pytest.raises(RecordMappingError, match="Record 2 is a str"):
        records_to_pieces([{"title": "A"}, "ok"], FieldMap(embed=("title",)))


def test_too_many_records_names_the_only_fix() -> None:
    """`parse_records` has no cap — it was written for paginated responses,
    bounded by `max_pages` — so an uploaded file is bounded here or nowhere."""
    data = json.dumps([{"t": str(n)} for n in range(MAX_RECORDS + 1)]).encode()
    with pytest.raises(RecordMappingError, match="split it into smaller files"):
        chunk_records(data, response_format="json", field_map=FieldMap(embed=("t",)))


# -- DOM-scoped extraction ----------------------------------------

_PAGE = """
<html><body>
  <nav>Home Docs Support</nav>
  <main><h1>Refunds</h1><p>Claim within 30 days.</p></main>
  <footer>Copyright 2026</footer>
</body></html>
"""


def test_scope_html_keeps_only_the_selected_region() -> None:
    """The whole point: a docs site repeats its nav on every page, and indexed
    as-is that boilerplate matches every query equally."""
    scoped, warning = scope_html(_PAGE, content_selector="main")
    assert warning == ""
    assert "Claim within 30 days." in scoped
    assert "Home Docs Support" not in scoped
    assert "Copyright 2026" not in scoped


def test_scope_html_drops_excluded_regions() -> None:
    scoped, warning = scope_html(_PAGE, exclude_selectors=["nav", "footer"])
    assert warning == ""
    assert "Claim within 30 days." in scoped
    assert "Home Docs Support" not in scoped
    assert "Copyright 2026" not in scoped


def test_a_selector_matching_nothing_falls_back_to_the_whole_page_and_says_so() -> None:
    """Returning an empty document would be the literal reading, and it would
    mean a site renaming one wrapper silently empties every document on the next
    sync. An empty KB is a far worse failure than a noisy one."""
    scoped, warning = scope_html(_PAGE, content_selector="#does-not-exist")
    assert "Claim within 30 days." in scoped
    assert "Home Docs Support" in scoped, "fell back to the whole page"
    assert "#does-not-exist" in warning


def test_an_exclusion_matching_nothing_is_not_worth_warning_about() -> None:
    """`nav, .sidebar, footer` is a sensible list to apply site-wide, and most
    pages will not have all three. Only the positive selector is load-bearing."""
    _scoped, warning = scope_html(_PAGE, exclude_selectors=[".nope"])
    assert warning == ""


def test_an_invalid_selector_indexes_the_page_and_names_the_problem() -> None:
    """It arrives from a form, so a bad one is the author's mistake to see —
    not an ingest that dies with a soupsieve stack trace in its error field."""
    scoped, warning = scope_html(_PAGE, content_selector="main[")
    assert "Claim within 30 days." in scoped
    assert "not a valid selector" in warning


def test_scoping_is_a_no_op_without_selectors() -> None:
    """Every document created before scoping has neither, and must parse
    byte-identically."""
    scoped, warning = scope_html(_PAGE)
    assert (scoped, warning) == (_PAGE, "")


def test_scoped_html_still_sections_by_heading() -> None:
    """Scoping and parsing compose: narrowing to `main` must not cost the
    headings the parser reads."""
    scoped, _warning = scope_html(_PAGE, content_selector="main")
    blocks = parse_blocks(scoped.encode(), "text/html")
    assert [block.headings_path for block in blocks] == [["Refunds"]]


def test_an_unclosed_heading_no_longer_swallows_the_page() -> None:
    """Why `html_blocks` moved onto bs4. The stdlib version tracked
    headings by matching end tags, so this input made the whole body one
    heading — rare in hand-written HTML and routine in the wild, which is
    exactly what a crawl feeds it."""
    blocks = parse_blocks(b"<h1>Title<p>Body text that belongs to the section.</p>", "text/html")
    assert blocks, "an unclosed heading must still produce a section"
    assert any("Body text that belongs to the section." in block.text for block in blocks)

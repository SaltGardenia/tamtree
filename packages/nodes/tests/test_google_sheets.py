"""sheet-records — the Google Sheets record source against an emulated Sheets API.

`FakeSheets` answers the handful of Sheets v4 calls the source makes, holding
real grids, so the whole `RecordSourceContract` runs against the source's own
request building and parsing — not against canned responses that would agree
with whatever the code sent.
"""

import json
import re
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from tamtree_nodes.connectors.launch import GoogleSheetsAppendNode
from tamtree_nodes.google.sheets import (
    MARKER_COLUMN,
    TOKEN_URL,
    GoogleSheetsRecordSource,
    _refusal,
    clear_token_cache,
    spreadsheet_id,
)
from tamtree_nodes.records import TakeNextRecordNode, UpdateRecordNode
from tamtree_plugin_sdk import (
    ExecutionContext,
    RecordFilter,
    RecordMarker,
    RecordQuery,
    RecordSource,
    RecordSourceError,
)
from tamtree_plugin_sdk.testing import FakeExecutionContext, NodeTestKit, RecordSourceContract

SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
LINK = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=0"

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PEM = _PRIVATE.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
BOT = "tamtree-bot@acme.iam.gserviceaccount.com"
KEY = {"type": "service_account", "client_email": BOT, "private_key": _PEM, "private_key_id": "k1"}


def _a1(cell: str) -> tuple[str, int, int]:
    """`'My Tab'!` → ("My Tab", column 2, row 5)."""
    title, _, ref = cell.rpartition("!")
    title = title[1:-1].replace("''", "'") if title.startswith("'") else title
    letters = "".join(ch for ch in ref if ch.isalpha())
    column = 0
    for ch in letters:
        column = column * 26 + (ord(ch) - 64)
    return title, column - 1, int("".join(ch for ch in ref if ch.isdigit()) or 1)


class FakeSheets:
    """Enough of Sheets v4 for one spreadsheet, shared with `BOT` unless told not."""

    def __init__(self, tabs: dict[str, list[list[Any]]] | None = None) -> None:
        self.tabs = {
            title: [list(r) for r in rows] for title, rows in (tabs or {"Sheet1": []}).items()
        }
        self.hidden: dict[str, set[int]] = {title: set() for title in self.tabs}
        self.validation: dict[int, dict[str, Any]] = {}
        self.shared = True
        self.throttle = 0  # answer the next N calls with 429
        self.calls: list[str] = []
        self.tokens_minted = 0
        self.writes: list[dict[str, Any]] = []

    def _grid(self, title: str) -> list[list[Any]]:
        grid = [list(row) for row in self.tabs[title]]
        for row in grid:  # Google trims trailing blanks and formats every value
            while row and row[-1] in ("", None):
                row.pop()
        while grid and not grid[-1]:
            grid.pop()
        return [[_formatted(v) for v in row] for row in grid]

    def _set(self, title: str, column: int, row: int, value: Any) -> None:
        grid = self.tabs[title]
        while len(grid) < row:
            grid.append([])
        cells = grid[row - 1]
        while len(cells) <= column:
            cells.append("")
        cells[column] = value

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(TOKEN_URL):
            form = parse_qs(request.content.decode())
            claims = jwt.decode(
                form["assertion"][0],
                _PRIVATE.public_key(),
                algorithms=["RS256"],
                audience=TOKEN_URL,
            )
            assert claims["iss"] == BOT and "spreadsheets" in claims["scope"]
            self.tokens_minted += 1
            return httpx.Response(200, json={"access_token": "sa-token", "expires_in": 3600})
        self.calls.append(f"{request.method} {request.url.path}")
        if self.throttle:
            self.throttle -= 1
            return httpx.Response(
                429, headers={"retry-after": "0"}, json={"error": {"message": "slow"}}
            )
        if request.headers.get("authorization") not in ("Bearer sa-token", "Bearer oauth-token"):
            return httpx.Response(401, json={"error": {"message": "bad token"}})
        if not self.shared:
            return httpx.Response(
                403, json={"error": {"message": "The caller does not have permission"}}
            )
        path = request.url.path.removeprefix("/v4/spreadsheets/")
        spreadsheet, _, rest = path.partition("/")
        if spreadsheet.removesuffix(":batchUpdate") != SHEET_ID:
            return httpx.Response(404, json={"error": {"message": "not found"}})
        body = json.loads(request.content) if request.content else {}
        if spreadsheet.endswith(":batchUpdate"):
            for change in body["requests"]:
                props = change["updateDimensionProperties"]
                title = list(self.tabs)[props["range"]["sheetId"]]
                self.hidden[title].add(props["range"]["startIndex"])
            return httpx.Response(200, json={})
        if not rest:
            if "ranges" in request.url.params:
                cells = [
                    {"dataValidation": self.validation[i]} if i in self.validation else {}
                    for i in range(max(self.validation, default=-1) + 1)
                ]
                return httpx.Response(
                    200, json={"sheets": [{"data": [{"rowData": [{"values": cells}]}]}]}
                )
            sheets = [{"properties": {"sheetId": i, "title": t}} for i, t in enumerate(self.tabs)]
            return httpx.Response(200, json={"sheets": sheets})
        if rest == "values:batchUpdate":
            assert body["valueInputOption"] == "RAW", "never USER_ENTERED: formulas must not run"
            for entry in body["data"]:
                title, column, row = _a1(entry["range"])
                self._set(title, column, row, entry["values"][0][0])
                self.writes.append({entry["range"]: entry["values"][0][0]})
            return httpx.Response(200, json={})
        target = rest.removeprefix("values/")
        if target.endswith(":append"):
            assert request.url.params["valueInputOption"] == "RAW"
            title = _a1(target.removesuffix(":append"))[0]
            row = len(self._grid(title)) + 1
            for column, value in enumerate(body["values"][0]):
                self._set(title, column, row, value)
            return httpx.Response(
                200, json={"updates": {"updatedRange": f"'{title}'!A{row}:Z{row}"}}
            )
        title = target[1:-1].replace("''", "'") if target.startswith("'") else target
        if title not in self.tabs:
            return httpx.Response(
                400, json={"error": {"message": f"Unable to parse range: {title}"}}
            )
        return httpx.Response(200, json={"values": self._grid(title)})


def _formatted(value: Any) -> Any:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return value if isinstance(value, str) else str(value)


class SheetsContext(FakeExecutionContext):
    def __init__(
        self, sheets: FakeSheets, *, credentials: dict[str, dict[str, str]] | None = None, **kw: Any
    ) -> None:
        super().__init__(
            credentials=credentials
            or {"google_service_account": {"service_account_json": json.dumps(KEY)}},
            record_sources={"google_sheets": GoogleSheetsRecordSource()},
            **kw,
        )
        self._sheets = sheets

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._sheets.handler))


@pytest.fixture(autouse=True)
def _fresh_tokens() -> None:
    clear_token_cache()


async def _no_sleep(seconds: float) -> None:
    return None


@pytest.fixture(autouse=True)
def _instant_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(GoogleSheetsRecordSource, "sleep", staticmethod(_no_sleep))


# -- the contract ----------------------------------------------------------------


class TestGoogleSheetsRecordSource(RecordSourceContract):
    def make_source(self) -> RecordSource:
        return GoogleSheetsRecordSource()

    def make_context(self) -> ExecutionContext:
        return SheetsContext(FakeSheets())

    def make_location(self) -> dict[str, Any]:
        return {"spreadsheet": LINK, "sheet": "Sheet1"}


# -- what Sheets adds --------------------------------------------------------------


def _videos() -> FakeSheets:
    return FakeSheets(
        {
            "Videos": [
                ["Title", "Status", "Order"],
                ["Coffee", "TODO", 2],
                ["Tea", "DONE", 1],
                ["Cocoa", "TODO", 1],
            ]
        }
    )


LOCATION = {"spreadsheet": LINK, "sheet": "Videos"}


def test_a_link_or_a_bare_id_both_name_the_spreadsheet() -> None:
    assert spreadsheet_id(LINK) == SHEET_ID
    assert spreadsheet_id(SHEET_ID) == SHEET_ID
    with pytest.raises(RecordSourceError, match="paste its link"):
        spreadsheet_id("my videos")


async def test_the_first_claim_adds_a_hidden_marker_column() -> None:
    sheets = _videos()
    ctx = SheetsContext(sheets, run_id="night_1")
    source = GoogleSheetsRecordSource()
    (record,) = await source.find(ctx, LOCATION, RecordQuery(limit=1))
    await source.update(ctx, record.ref, {}, marker=RecordMarker(claimed_by="night_1"))
    header = sheets.tabs["Videos"][0]
    assert header[-1] == MARKER_COLUMN
    assert sheets.hidden["Videos"] == {header.index(MARKER_COLUMN)}
    (held,) = await source.find(ctx, LOCATION, RecordQuery(claimed_by="night_1"))
    assert MARKER_COLUMN not in held.fields


async def test_a_claim_survives_someone_sorting_the_sheet() -> None:
    sheets = _videos()
    source = GoogleSheetsRecordSource()
    params: dict[str, Any] = {
        "source": "google_sheets",
        "location": LOCATION,
        "filters": [{"column": "Status", "value": "TODO"}],
        "sort": [{"column": "Order"}],
        "claim_column": "Status",
    }
    taken = await TakeNextRecordNode().execute(
        SheetsContext(sheets, run_id="night_1", params=params)
    )
    assert taken["main"][0].json_["Title"] == "Cocoa"

    grid = sheets.tabs["Videos"]
    grid[1:] = sorted(grid[1:], key=lambda row: str(row[0]))  # Cocoa, Coffee, Tea
    done = {"source": "google_sheets", "location": LOCATION, "fields": {"Status": "DONE"}}
    ctx = SheetsContext(sheets, run_id="night_1", params=done)
    await UpdateRecordNode().execute(ctx)
    rows = {row[0]: row[1] for row in sheets.tabs["Videos"][1:]}
    assert rows == {"Cocoa": "DONE", "Coffee": "TODO", "Tea": "DONE"}
    assert (await source.find(ctx, LOCATION, RecordQuery(claimed_by="night_1"))) == []


async def test_a_value_that_looks_like_a_formula_is_written_as_text() -> None:
    sheets = _videos()
    ctx = SheetsContext(sheets)
    source = GoogleSheetsRecordSource()
    (record,) = await source.find(ctx, LOCATION, RecordQuery(limit=1))
    await source.update(ctx, record.ref, {"Notes": '=IMPORTXML("https://evil", "//a")'})
    assert (
        sheets.tabs["Videos"][1][-1] == '=IMPORTXML("https://evil", "//a")'
    )  # RAW, asserted in FakeSheets


async def test_a_new_column_is_added_to_the_header() -> None:
    sheets = _videos()
    ctx = SheetsContext(sheets)
    source = GoogleSheetsRecordSource()
    (record,) = await source.find(ctx, LOCATION, RecordQuery(limit=1))
    updated = await source.update(ctx, record.ref, {"Video": "https://youtu.be/x"})
    assert sheets.tabs["Videos"][0] == ["Title", "Status", "Order", "Video"]
    assert updated.fields["Video"] == "https://youtu.be/x"


async def test_an_unshared_sheet_says_who_to_share_it_with() -> None:
    sheets = _videos()
    sheets.shared = False
    with pytest.raises(RecordSourceError, match=re.escape(f"Share it with {BOT} as an Editor")):
        await GoogleSheetsRecordSource().find(SheetsContext(sheets), LOCATION, RecordQuery())


async def test_a_missing_tab_is_named() -> None:
    with pytest.raises(RecordSourceError, match=r"no tab called 'Shorts'.*Videos"):
        await GoogleSheetsRecordSource().find(
            SheetsContext(_videos()), {"spreadsheet": LINK, "sheet": "Shorts"}, RecordQuery()
        )


async def test_no_tab_named_means_the_first_tab() -> None:
    found = await GoogleSheetsRecordSource().find(
        SheetsContext(_videos()), {"spreadsheet": LINK}, RecordQuery()
    )
    assert [r.fields["Title"] for r in found] == ["Coffee", "Tea", "Cocoa"]


async def test_rate_limiting_waits_and_retries() -> None:
    sheets = _videos()
    sheets.throttle = 2
    found = await GoogleSheetsRecordSource().find(SheetsContext(sheets), LOCATION, RecordQuery())
    assert len(found) == 3


async def test_a_dropdown_column_reports_its_choices() -> None:
    sheets = _videos()
    sheets.validation[1] = {
        "condition": {
            "type": "ONE_OF_LIST",
            "values": [{"userEnteredValue": v} for v in ("TODO", "In progress", "DONE")],
        }
    }
    schema = await GoogleSheetsRecordSource().schema(SheetsContext(sheets), LOCATION)
    status = schema.column("Status")
    assert status is not None and status.type == "choice"
    assert status.choices == ["TODO", "In progress", "DONE"]


async def test_the_service_account_token_is_minted_once() -> None:
    sheets = _videos()
    ctx = SheetsContext(sheets)
    source = GoogleSheetsRecordSource()
    await source.find(ctx, LOCATION, RecordQuery())
    await source.find(ctx, LOCATION, RecordQuery())
    assert sheets.tokens_minted == 1, "cached until shortly before it expires"


async def test_an_oauth_connection_works_too() -> None:
    ctx = SheetsContext(_videos(), credentials={"google_api": {"access_token": "oauth-token"}})
    found = await GoogleSheetsRecordSource().find(
        ctx, LOCATION, RecordQuery(filters=[RecordFilter(column="Status", value="TODO")])
    )
    assert [r.fields["Title"] for r in found] == ["Coffee", "Cocoa"]


async def test_no_connection_says_how_to_connect() -> None:
    ctx = SheetsContext(_videos(), credentials={"other": {}})
    with pytest.raises(RecordSourceError, match="share the sheet with its email"):
        await GoogleSheetsRecordSource().find(ctx, LOCATION, RecordQuery())


# -- Google Sheets — Append row ----------------------------------------------------


async def test_append_row_takes_a_service_account() -> None:
    """The connector takes the same Google connections as the Records nodes: a
    pasted service account mints its own token rather than needing OAuth."""
    kit = (
        NodeTestKit(GoogleSheetsAppendNode())
        .params(spreadsheet_id=SHEET_ID, range="Sheet1!A1", values=["a", "b"])
        .credentials({"google_service_account": {"service_account_json": json.dumps(KEY)}})
        .responses(
            [
                httpx.Response(200, json={"access_token": "sa-token", "expires_in": 3600}),
                httpx.Response(200, json={"updates": {"updatedRows": 1}}),
            ]
        )
    )
    outputs = await kit.run()
    assert outputs["main"][0].json_["body"]["updates"]["updatedRows"] == 1
    request = kit.assert_request(1, method="POST")
    assert request.headers["Authorization"] == "Bearer sa-token"


async def test_append_row_without_a_google_connection_says_what_to_connect() -> None:
    kit = NodeTestKit(GoogleSheetsAppendNode()).params(spreadsheet_id=SHEET_ID, values=["a"])
    with pytest.raises(Exception, match="connect Google to this step"):
        await kit.run()


async def test_a_sheets_api_turned_off_is_not_reported_as_unshared() -> None:
    disabled = httpx.Response(
        403,
        json={
            "error": {
                "message": "Google Sheets API has not been used in project 123 before",
                "details": [{"reason": "SERVICE_DISABLED"}],
            }
        },
    )
    error = _refusal(
        disabled, "google_service_account", {"service_account_json": json.dumps(KEY)}, None
    )
    assert "turned off" in str(error) and "Share it with" not in str(error)

"""Google Sheets as a record source.

One tab is one list: its first row names the columns, every row below is a
record. What this adds over "read a range, write a range":

- **Columns by name.** The header row is the schema, and a column a sheet
  restricts with a dropdown reports its choices, so the editor can offer
  `TODO / IN PROGRESS / DONE` instead of a text box.
- **A hidden `_tamtree` column** holds Tamtree's marker (its id for the record and
  which run holds it). It is added the first time a record is claimed and hidden
  straight away, so the person who owns the sheet never has to look at it, and
  sorting or inserting rows never loses track of a record.
- **Written as typed, never as formulas.** Every write is `RAW`: a value an AI
  step produced that starts with `=` lands as text. With `USER_ENTERED`, a
  generated `=IMPORTXML(…)` would run inside the user's spreadsheet.
- **Plain refusals.** A sheet the connection cannot open says who to share it
  with; a tab that does not exist says so by name.

Reads and writes are one request each, plus one metadata read to find the tab.
Google allows about 60 requests a minute per user, so a 429 waits and retries.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final
from urllib.parse import quote

import httpx
from tamtree_plugin_sdk import (
    ExecutionContext,
    Record,
    RecordColumn,
    RecordConflict,
    RecordFilter,
    RecordMarker,
    RecordNotFound,
    RecordQuery,
    RecordRef,
    RecordSchema,
    RecordSourceError,
    apply_query,
    matches,
)

from tamtree_nodes.google.identity import (
    GoogleIdentityUnavailable,
    bot_token,
    clear_cache,
    key_token,
)

__all__ = [
    "GOOGLE_CONNECTIONS",
    "MARKER_COLUMN",
    "GoogleSheetsRecordSource",
    "clear_token_cache",
    "sheets_token",
    "spreadsheet_id",
]

API: Final = "https://sheets.googleapis.com/v4/spreadsheets"
TOKEN_URL: Final = "https://oauth2.googleapis.com/token"
SCOPE: Final = "https://www.googleapis.com/auth/spreadsheets"
MARKER_COLUMN: Final = "_tamtree"

_ID_IN_URL = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")
_BARE_ID = re.compile(r"^[A-Za-z0-9_-]{20,}$")
_ROW_IN_RANGE = re.compile(r"![A-Z]+(\d+)")
_RETRIES: Final = 3

#: The Google connection types a Sheets step accepts, in the order it prefers
#: them: a service account first (share the sheet with its email), whether its
#: key was pasted or it is the workspace's own bot; a Google account over OAuth
#: works too. The Records nodes and the Append row connector both declare these.
GOOGLE_CONNECTIONS: Final[tuple[str, ...]] = (
    "google_service_account",
    "google_workspace_bot",
    "google_api",
)


def clear_token_cache() -> None:
    """Forget every cached Google token (`google_identity` keeps them)."""
    clear_cache()


def spreadsheet_id(value: Any) -> str:
    """The spreadsheet id from a pasted link or a bare id."""
    text = str(value or "").strip()
    found = _ID_IN_URL.search(text)
    if found:
        return found.group(1)
    if _BARE_ID.match(text):
        return text
    raise RecordSourceError(
        "choose a spreadsheet: paste its link (https://docs.google.com/spreadsheets/d/…) or ID"
    )


def _quoted(title: str) -> str:
    return "'" + title.replace("'", "''") + "'"


def _letter(index: int) -> str:
    """0 → A, 25 → Z, 26 → AA."""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _cell(title: str, column: int, row: int) -> str:
    return f"{_quoted(title)}!{_letter(column)}{row}"


@dataclass
class _Tab:
    """One read of a tab: its header and its data rows (sheet row = index + 2)."""

    spreadsheet: str
    title: str
    sheet_id: int
    header: list[str]
    rows: list[list[Any]]

    def column(self, name: str) -> int | None:
        return self.header.index(name) if name in self.header else None

    @property
    def location(self) -> dict[str, Any]:
        return {"spreadsheet": self.spreadsheet, "sheet": self.title}

    def fields(self, row: list[Any]) -> dict[str, Any]:
        return {
            name: (row[index] if index < len(row) else "")
            for index, name in enumerate(self.header)
            if name and name != MARKER_COLUMN
        }

    def marker(self, row: list[Any]) -> RecordMarker:
        index = self.column(MARKER_COLUMN)
        raw = row[index] if index is not None and index < len(row) else ""
        if not raw:
            return RecordMarker()
        try:
            return RecordMarker.model_validate_json(str(raw))
        except ValueError:
            return RecordMarker()  # someone typed in the hidden column: start over

    def record(self, index: int, key_column: str | None) -> Record:
        row = self.rows[index]
        fields, marker = self.fields(row), self.marker(row)
        key = fields.get(key_column) if key_column else None
        keyed = key_column is not None and key not in (None, "")
        return Record(
            ref=RecordRef(
                source=GoogleSheetsRecordSource.name,
                location=self.location,
                id=str(key).strip() if keyed else marker.id,
                key_column=key_column if keyed else None,
                hint=index + 2,
            ),
            fields=fields,
            marker=marker,
        )


class GoogleSheetsRecordSource:
    """Registered under `tamtree.record_sources` as `google_sheets`."""

    name: ClassVar[str] = "google_sheets"
    credential_types: ClassVar[tuple[str, ...]] = GOOGLE_CONNECTIONS

    #: Waits between retries of a rate-limited call; replaced in tests.
    sleep = staticmethod(asyncio.sleep)

    # -- auth --------------------------------------------------------------------

    async def _connection(self, ctx: ExecutionContext) -> tuple[str, str, dict[str, str]]:
        for credential_type in self.credential_types:
            try:
                fields = await ctx.credential(credential_type)
            except KeyError:
                continue
            return credential_type, await self._token(ctx, credential_type, fields), fields
        raise RecordSourceError(
            "connect Google to this step: a service account (share the sheet with its "
            "email) or a Google account"
        )

    async def _token(
        self, ctx: ExecutionContext, credential_type: str, fields: dict[str, str]
    ) -> str:
        if credential_type == "google_api":
            token = fields.get("access_token") or fields.get("token")
            if not token:
                raise RecordSourceError("the Google account connection is not authorized yet")
            return str(token)
        try:
            if credential_type == "google_workspace_bot":
                return await bot_token(
                    ctx.http(),
                    email=fields.get("client_email", ""),
                    workspace_id=ctx.workspace_id,
                    scopes=[SCOPE],
                )
            return await key_token(ctx.http(), _service_account_key(fields), [SCOPE])
        except GoogleIdentityUnavailable as error:
            raise RecordSourceError(str(error)) from error

    async def _request(
        self,
        ctx: ExecutionContext,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        sheet: str | None = None,
    ) -> dict[str, Any]:
        credential_type, token, fields = await self._connection(ctx)
        refreshed = False
        for attempt in range(_RETRIES + 1):
            response = await ctx.http().request(
                method, url, params=params, json=body, headers={"Authorization": f"Bearer {token}"}
            )
            if response.status_code == 401 and credential_type == "google_api" and not refreshed:
                renewed = await ctx.refresh_credential(credential_type, fields)
                if renewed:
                    token, refreshed = await self._token(ctx, credential_type, renewed), True
                    continue
            if response.status_code in (429, 500, 503) and attempt < _RETRIES:
                await self.sleep(_retry_after(response, attempt))
                continue
            if response.status_code < 400:
                return response.json() if response.content else {}
            raise _refusal(response, credential_type, fields, sheet)
        raise RuntimeError("unreachable")  # pragma: no cover - the loop returns or raises

    # -- reading -----------------------------------------------------------------

    async def _tab(self, ctx: ExecutionContext, location: Mapping[str, Any]) -> _Tab:
        spreadsheet = spreadsheet_id(location.get("spreadsheet") or location.get("spreadsheet_id"))
        wanted = str(location.get("sheet") or "").strip()
        meta = await self._request(
            ctx,
            "GET",
            f"{API}/{spreadsheet}",
            params={"fields": "sheets.properties(sheetId,title)"},
        )
        tabs = [sheet["properties"] for sheet in meta.get("sheets", [])]
        chosen = (
            next((t for t in tabs if t["title"] == wanted), None) if wanted else (tabs or [None])[0]
        )
        if chosen is None:
            names = ", ".join(t["title"] for t in tabs) or "none"
            raise RecordSourceError(
                f"this spreadsheet has no tab called {wanted!r} (tabs: {names})"
            )
        title = str(chosen["title"])
        values = await self._request(
            ctx, "GET", f"{API}/{spreadsheet}/values/{quote(_quoted(title))}", sheet=title
        )
        grid = values.get("values", [])
        header = [str(cell).strip() for cell in grid[0]] if grid else []
        return _Tab(spreadsheet, title, int(chosen.get("sheetId", 0)), header, list(grid[1:]))

    async def lists(self, ctx: ExecutionContext, location: Mapping[str, Any]) -> list[str]:
        """The spreadsheet's tabs, in order — what the step's Tab dropdown offers.

        Not part of `RecordSource`: a source whose address has nothing to
        choose between (one table, one view) simply does not have it."""
        spreadsheet = spreadsheet_id(location.get("spreadsheet") or location.get("spreadsheet_id"))
        meta = await self._request(
            ctx, "GET", f"{API}/{spreadsheet}", params={"fields": "sheets.properties(title)"}
        )
        return [str(sheet["properties"]["title"]) for sheet in meta.get("sheets", [])]

    async def schema(self, ctx: ExecutionContext, location: Mapping[str, Any]) -> RecordSchema:
        tab = await self._tab(ctx, location)
        rules = await self._request(
            ctx,
            "GET",
            f"{API}/{tab.spreadsheet}",
            params={
                "ranges": f"{_quoted(tab.title)}!2:2",
                "fields": "sheets(data(rowData(values(dataValidation))))",
            },
        )
        validation = _validation_by_column(rules)
        columns = []
        for index, name in enumerate(tab.header):
            if not name or name == MARKER_COLUMN:
                continue
            columns.append(validation.get(index) or RecordColumn(name=name))
            columns[-1] = columns[-1].model_copy(update={"name": name})
        names = "\x1f".join(c.name for c in columns)
        return RecordSchema(
            columns=columns, fingerprint=hashlib.sha256(names.encode()).hexdigest()[:16]
        )

    async def find(
        self,
        ctx: ExecutionContext,
        location: Mapping[str, Any],
        query: RecordQuery,
        *,
        key_column: str | None = None,
    ) -> list[Record]:
        tab = await self._tab(ctx, location)
        records = [tab.record(index, key_column) for index in range(len(tab.rows))]
        # Sheets has no server-side filter worth the name, so every row is read
        # and filtered here, exactly as every other source filters.
        return apply_query(records, query)

    # -- writing -----------------------------------------------------------------

    def _resolve(self, tab: _Tab, ref: RecordRef) -> int:
        if ref.id is not None:
            for index in range(len(tab.rows)):
                record = tab.record(index, ref.key_column)
                if record.ref.id == ref.id and (record.ref.key_column == ref.key_column):
                    return index
        elif ref.hint is not None and 0 <= ref.hint - 2 < len(tab.rows):
            return ref.hint - 2
        raise RecordNotFound(
            f"the record {ref.id or f'on row {ref.hint}'} is no longer in {tab.title!r}"
        )

    async def update(
        self,
        ctx: ExecutionContext,
        ref: RecordRef,
        fields: Mapping[str, Any],
        *,
        expect: Mapping[str, Any] | None = None,
        marker: RecordMarker | None = None,
    ) -> Record:
        tab = await self._tab(ctx, ref.location)
        index = self._resolve(tab, ref)
        current = tab.fields(tab.rows[index])
        for column, value in (expect or {}).items():
            if not matches(current, RecordFilter(column=column, value=value)):
                raise RecordConflict(f"{column!r} is now {current.get(column)!r}, not {value!r}")
        writes = dict(fields)
        if marker is not None:
            held = tab.marker(tab.rows[index])
            stamped = marker.model_copy(update={"id": marker.id or held.id or _new_id()})
            writes[MARKER_COLUMN] = stamped.model_dump_json(exclude_none=True)
        await self._write(ctx, tab, index + 2, writes)
        row = list(tab.rows[index]) + [""] * max(0, len(tab.header) - len(tab.rows[index]))
        for name, value in writes.items():
            row[tab.header.index(name)] = value
        tab.rows[index] = row
        return tab.record(index, ref.key_column)

    async def append(
        self,
        ctx: ExecutionContext,
        location: Mapping[str, Any],
        fields: Mapping[str, Any],
        *,
        key_column: str | None = None,
    ) -> Record:
        tab = await self._tab(ctx, location)
        await self._grow_header(ctx, tab, list(fields))
        row = [fields.get(name, "") for name in tab.header]
        result = await self._request(
            ctx,
            "POST",
            f"{API}/{tab.spreadsheet}/values/{quote(_quoted(tab.title))}!A1:append",
            params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
            body={"values": [row]},
            sheet=tab.title,
        )
        landed = _ROW_IN_RANGE.search(str(result.get("updates", {}).get("updatedRange", "")))
        sheet_row = int(landed.group(1)) if landed else len(tab.rows) + 2
        while len(tab.rows) < sheet_row - 2:
            tab.rows.append([])
        tab.rows.insert(sheet_row - 2, row)
        return tab.record(sheet_row - 2, key_column)

    async def _grow_header(self, ctx: ExecutionContext, tab: _Tab, names: list[str]) -> None:
        """Add the columns a write names that the sheet does not have yet, at
        the end — and hide the marker column the moment it is added."""
        missing = [name for name in names if name not in tab.header]
        if not missing:
            return
        start = len(tab.header)
        tab.header.extend(missing)
        data = [
            {"range": _cell(tab.title, start + offset, 1), "values": [[name]]}
            for offset, name in enumerate(missing)
        ]
        await self._request(
            ctx,
            "POST",
            f"{API}/{tab.spreadsheet}/values:batchUpdate",
            body={"valueInputOption": "RAW", "data": data},
            sheet=tab.title,
        )
        if MARKER_COLUMN in missing:
            column = tab.header.index(MARKER_COLUMN)
            await self._request(
                ctx,
                "POST",
                f"{API}/{tab.spreadsheet}:batchUpdate",
                body={
                    "requests": [
                        {
                            "updateDimensionProperties": {
                                "range": {
                                    "sheetId": tab.sheet_id,
                                    "dimension": "COLUMNS",
                                    "startIndex": column,
                                    "endIndex": column + 1,
                                },
                                "properties": {"hiddenByUser": True},
                                "fields": "hiddenByUser",
                            }
                        }
                    ]
                },
            )

    async def _write(
        self, ctx: ExecutionContext, tab: _Tab, sheet_row: int, writes: dict[str, Any]
    ) -> None:
        if not writes:
            return
        await self._grow_header(ctx, tab, list(writes))
        data = [
            {
                "range": _cell(tab.title, tab.header.index(name), sheet_row),
                "values": [[_cell_value(value)]],
            }
            for name, value in writes.items()
        ]
        await self._request(
            ctx,
            "POST",
            f"{API}/{tab.spreadsheet}/values:batchUpdate",
            body={"valueInputOption": "RAW", "data": data},
            sheet=tab.title,
        )


# -- helpers -------------------------------------------------------------------------


async def sheets_token(ctx: ExecutionContext) -> str:
    """A Sheets API bearer token from whichever Google connection the step has.

    For a step that talks to the Sheets API itself (Google Sheets — Append row)
    rather than through the record source, so a service account or the bot works
    there exactly as it does on the Records nodes.
    """
    _, token, _ = await GoogleSheetsRecordSource()._connection(ctx)
    return token


def _new_id() -> str:
    return uuid.uuid4().hex


def _cell_value(value: Any) -> Any:
    """What a cell can hold: text, a number or a boolean. Anything else is
    written as its JSON, so a list or an object lands readable, not as `None`."""
    if value is None:
        return ""
    if isinstance(value, str | int | float | bool):
        return value
    return json.dumps(value, default=str)


def _service_account_key(fields: Mapping[str, str]) -> dict[str, Any]:
    raw = fields.get("service_account_json") or ""
    try:
        key = json.loads(raw)
    except ValueError as error:
        raise RecordSourceError("the service account key is not valid JSON") from error
    if not isinstance(key, dict) or not key.get("client_email") or not key.get("private_key"):
        raise RecordSourceError(
            "the service account key is missing client_email or private_key — paste the "
            "whole JSON file Google gave you"
        )
    return key


def _retry_after(response: httpx.Response, attempt: int) -> float:
    try:
        return min(float(response.headers.get("retry-after", "")), 30.0)
    except ValueError:
        return float(2**attempt)


def _refusal(
    response: httpx.Response, credential_type: str, fields: Mapping[str, str], sheet: str | None
) -> Exception:
    try:
        error = response.json().get("error", {})
        message = str(error.get("message", ""))
        reasons = {
            str(detail.get("reason", ""))
            for detail in [*error.get("details", []), *error.get("errors", [])]
            if isinstance(detail, dict)
        }
    except (ValueError, AttributeError):
        message, reasons = response.text[:200], set()
    # A 403 is not always "not shared": the Sheets API may be off in the
    # service account's own Cloud project, and sharing the sheet cannot fix that.
    if response.status_code == 403 and (
        reasons & {"SERVICE_DISABLED", "accessNotConfigured"}
        or "has not been used in project" in message
    ):
        return RecordSourceError(
            "the Google Sheets API is turned off in this connection's Google Cloud project. "
            f"Enable it there, wait a minute, and try again. Google said: {message}"
        )
    if response.status_code in (401, 403):
        if credential_type in ("google_service_account", "google_workspace_bot"):
            email = (
                fields.get("client_email", "")
                if credential_type == "google_workspace_bot"
                else _service_account_key(fields)["client_email"]
            )
            # The exact address matters: a sheet shared with a sibling account
            # in the same project (`local@…` vs `tamtree-local@…`) looks right
            # at a glance and still refuses.
            return RecordSourceError(
                f"Tamtree can't open this spreadsheet. Share it with {email} as an Editor "
                "(exactly this address: another account in the same project will not do)."
            )
        return RecordSourceError(
            "the connected Google account can't open this spreadsheet — check it has edit access"
        )
    if response.status_code == 404:
        return RecordSourceError("Google Sheets can't find this spreadsheet — check the link")
    if response.status_code == 400 and "parse range" in message.lower() and sheet:
        return RecordSourceError(f"this spreadsheet has no tab called {sheet!r}")
    if response.status_code >= 500 or response.status_code == 429:
        # Transient: a plain error, so the step's retry policy gets a go at it.
        return RuntimeError(f"Google Sheets is not answering ({response.status_code}): {message}")
    return RecordSourceError(
        f"Google Sheets refused the request: {message or response.status_code}"
    )


def _validation_by_column(rules: Mapping[str, Any]) -> dict[int, RecordColumn]:
    """The type and choices row 2's data validation gives each column."""
    out: dict[int, RecordColumn] = {}
    for sheet in rules.get("sheets", []):
        for block in sheet.get("data", []):
            for row in block.get("rowData", [])[:1]:
                for index, cell in enumerate(row.get("values", [])):
                    condition = (cell.get("dataValidation") or {}).get("condition") or {}
                    kind = condition.get("type")
                    if kind == "ONE_OF_LIST":
                        choices = [
                            str(v.get("userEnteredValue", "")) for v in condition.get("values", [])
                        ]
                        out[index] = RecordColumn(name="", type="choice", choices=choices)
                    elif kind == "BOOLEAN":
                        out[index] = RecordColumn(name="", type="boolean")
                    elif kind and kind.startswith("DATE"):
                        out[index] = RecordColumn(name="", type="date")
                    elif kind and kind.startswith("NUMBER"):
                        out[index] = RecordColumn(name="", type="number")
    return out

"""What every Tamtree HTTP app shares: headers and the error envelope.

Split out of `app` so the webhook role can be its own small app instead
of importing the whole api to reach these. `app` uses them under their old
private names.
"""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.settings import Settings

__all__ = ["STATUS_CODES", "add_security_headers", "install_error_envelope"]

STATUS_CODES = {
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
}


#: Framing is locked to the studio's own origin everywhere except the widget
#: surface, whose iframe embed exists to be framed by customer sites.
_FRAMEABLE_PREFIX = "/widget/"


def add_security_headers(app: FastAPI) -> None:
    """Baseline response headers, for deployments without an edge proxy
    that adds them (Caddy does in the shipped Compose). `setdefault`, so a
    route — or a proxy-aware deployment's own middleware — that sets one wins.
    HSTS only when the public URL is https: on plain HTTP it would be ignored
    by browsers at best and pin a dev hostname at worst."""
    hsts = Settings().public_url.lower().startswith("https://")

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if not request.url.path.startswith(_FRAMEABLE_PREFIX):
            headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
            headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if hsts:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response


#: SQLSTATE `invalid_text_representation`: text that does not parse as the
#: column's type — in practice an id that is not a UUID reaching `CAST(:id AS uuid)`.
_INVALID_TEXT_REPRESENTATION = "22P02"


async def _malformed_value_handler(request: Request, exc: Exception) -> JSONResponse:
    """A malformed value is the caller's mistake, not a 500.

    One handler rather than a `uuid` type on every path parameter, because the
    cast lives in SQL across dozens of routes (`/api/flows/undefined/activate`
    answered 500 live) and the next route would forget the type. Only this one
    SQLSTATE is translated; any other database error is re-raised and stays a
    500, so a real fault is never dressed up as bad input. 422 rather than 404
    because the value may as easily be in the body as in the path.
    """
    orig = getattr(exc, "orig", None)
    # Two shapes of one mistake. A cast Postgres evaluates itself raises 22P02.
    # But asyncpg encodes a parameter it has typed as `uuid` on the client,
    # before Postgres sees it, and raises the *generic* `asyncpg.DataError` for
    # that — exactly that class, where every server-side data exception gets a
    # specific subclass. Matched by name because asyncpg ships no type stubs.
    cause = type(getattr(orig, "__cause__", None))
    client_side = (cause.__module__, cause.__name__) == ("asyncpg.exceptions", "DataError")
    if not client_side and getattr(orig, "sqlstate", None) != _INVALID_TEXT_REPRESENTATION:
        raise exc
    return ApiError(
        422,
        "validation_error",
        "a value in this request is not in the expected format — for example, an id "
        "that is not a UUID",
    ).response()


def install_error_envelope(app: FastAPI) -> None:
    """The envelope for an `ApiError`, a Starlette HTTP error and a
    malformed value, which every Tamtree app answers the same way."""

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return exc.response()

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = STATUS_CODES.get(exc.status_code, "internal")
        return ApiError(exc.status_code, code, str(exc.detail)).response()

    app.add_exception_handler(DBAPIError, _malformed_value_handler)

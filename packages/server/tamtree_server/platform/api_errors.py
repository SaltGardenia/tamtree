"""The error envelope, for every surface that answers HTTP.

Split out of `v1`. Modules that only need to refuse something, such as
trigger registration, the webhook and the promotion gate, imported `/v1` for
this one class, and `/v1` brings the MCP server and uvicorn with it, so a
worker that registered a trigger carried the whole API layer. `v1` re-exports
it.
"""

from typing import Any

from starlette.responses import JSONResponse

__all__ = ["ApiError"]


class ApiError(Exception):
    """Error envelope: {"error": {code, message, detail}}."""

    def __init__(self, status: int, code: str, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail

    def response(self) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": self.code, "message": self.message, "detail": self.detail}},
            status_code=self.status,
        )

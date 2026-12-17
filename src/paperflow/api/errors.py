"""Error envelopes and HTTP mapping for the web API."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from paperflow.core.db import PaperFlowError

logger = logging.getLogger("paperflow.api")

_CONFLICT_CODES = frozenset(
    {
        "ERR_DRAFT_CHANGED",
        "ERR_BASELINE_CHANGED",
        "ERR_BASELINE_PREVIEW_STALE",
        "ERR_PROTECTED_BASELINE_MISMATCH",
        "ERR_MANIFEST_CHANGED",
        "ERR_MANIFEST_NOT_LOCKED",
        "ERR_MIGRATION_DIRTY",
        "ERR_MIGRATION_OUTPUT_EXISTS",
        "ERR_WORD_BASELINE_EXISTS",
        "ERR_WORD_OUTPUT_EXISTS",
        "ERR_WORD_PROPOSAL_STATUS",
        "ERR_WORD_PROPOSAL_NOT_PENDING",
        "ERR_WORD_BASELINE_STALE",
        "ERR_OUTLINE_BASELINE_MISMATCH",
        "ERR_PDF_CHANGED",
        "ERR_INDEX_NOT_BUILT",
        "ERR_INDEX_INCOMPLETE",
        "ERR_INDEX_MODEL_MISMATCH",
        "ERR_REBUTTAL_VERSION_CONFLICT",
        "ERR_REBUTTAL_LOC_CONFLICT",
        "ERR_REBUTTAL_DUPLICATE_ORDER",
        "ERR_REBUTTAL_DIFF_BUSY",
        "ERR_REBUTTAL_LOC_BUSY",
        # v2 Milestone 2+ conflict codes
        "ERR_DB_MIGRATION_BUSY",
        "ERR_DOC_READONLY_COMPAT",
        "ERR_DOC_ALREADY_MIGRATED",
        "ERR_DOC_VERSION_CONFLICT",
        "ERR_WORKTREE_STALE",
        "ERR_WORKTREE_ALREADY_UNDONE",
        "ERR_WORKTREE_GIT_BUSY",
        "ERR_MERGE_CONFLICT",
        "ERR_METRICS_VERSION_CONFLICT",
        "ERR_FIGURE_CONFLICT",
        "ERR_TASK_BUSY",
        "ERR_TASK_NOT_ABORTABLE",
        "ERR_TASK_OWNED_BY_OTHER_INSTANCE",
        "ERR_SELECTION_RELOCATE_REQUIRED",
        "ERR_AGENT_PERMISSION_REPLY",
        "ERR_DEMO_WORKSPACE_NOT_EMPTY",
        "ERR_WORKSPACE_LEGACY_PRESENT",
        "ERR_PAPER_ALREADY_EXISTS",
        "ERR_DOC_ALREADY_EXISTS",
    }
)
_UNSUPPORTED_MEDIA_TYPE_CODES = frozenset(
    {
        "ERR_AGENT_CONTENT_TYPE",
        "ERR_ASSET_CONTENT_TYPE",
        "ERR_FIGURE_CONTENT_TYPE",
        "ERR_IMPORT_CONTENT_TYPE",
        "ERR_METRICS_CONTENT_TYPE",
        "ERR_REBUTTAL_CONTENT_TYPE",
        "ERR_WORD_CONTENT_TYPE",
    }
)
_BAD_REQUEST_CODES = frozenset(
    {
        "ERR_DOC_MIGRATION_CONFIRMATION_REQUIRED",
    }
)
_NOT_FOUND_CODES = frozenset(
    {
        "ERR_SLOT_CONTEXT",
        "ERR_OUTLINE_MISSING",
        "ERR_DRAFT_MISSING",
    }
)
_INTERNAL_CODES = frozenset(
    {
        "ERR_INTERNAL",
        "ERR_WORKTREE_CREATE_FAILED",
        "ERR_WORKTREE_PUBLISH_FAILED",
        "ERR_DEMO_BOOTSTRAP_FAILED",
        "ERR_WORKSPACE_WRITE_FAILED",
        "ERR_IMPORT_READ_FAILED",
    }
)
_NOT_FOUND_SUFFIX = "_NOT_FOUND"

_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def apply_response_headers(response: Response) -> Response:
    response.headers.setdefault("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers.setdefault("Cache-Control", "no-store")
    return response


class ApiError(Exception):
    """A route-level failure with a stable code and explicit HTTP status."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        status_code: int = 400,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.status_code = status_code
        self.details = dict(details) if details is not None else None

    def payload(self) -> dict[str, object]:
        body: dict[str, object] = {
            "ok": False,
            "error_code": self.code,
            "message": self.message,
            "hint": self.hint,
        }
        if self.details is not None:
            body["details"] = self.details
        return body


def status_for_code(code: str) -> int:
    if code in _BAD_REQUEST_CODES:
        return 400
    if code in _CONFLICT_CODES or code in {"ERR_AGENT_CONFIG_CONFLICT","ERR_TASK_PREVIEW_CHANGED"}:
        return 409
    if code in _UNSUPPORTED_MEDIA_TYPE_CODES:
        return 415
    if code.endswith(_NOT_FOUND_SUFFIX) or code in _NOT_FOUND_CODES:
        return 404
    if code in _INTERNAL_CODES:
        return 500
    return 422


def payload_for_exception(exc: BaseException) -> tuple[dict[str, object], int]:
    """Translate an engine exception into the public error envelope."""

    details = getattr(exc, "details", None)
    if isinstance(details, Mapping):
        safe_details: dict[str, object] | None = dict(details)
    else:
        safe_details = None
    current_version = getattr(exc, "current_version", None)
    if isinstance(current_version, int):
        safe_details = {**(safe_details or {}), "current_version": current_version}
    if isinstance(exc, PaperFlowError):
        code = getattr(exc, "code", None)
        message = getattr(exc, "message", None)
        hint = getattr(exc, "hint", None)
        if isinstance(code, str):
            body: dict[str, object] = {
                "ok": False,
                "error_code": code,
                "message": message if isinstance(message, str) else str(exc),
                "hint": hint if isinstance(hint, str) else "",
            }
            if safe_details is not None:
                body["details"] = safe_details
            return body, status_for_code(code)
        return (
            {
                "ok": False,
                "error_code": "ERR_ENGINE",
                "message": str(exc),
                "hint": "Fix the workspace state and retry.",
            },
            422,
        )
    return (
        {
            "ok": False,
            "error_code": "ERR_INTERNAL",
            "message": "The server could not complete this request.",
            "hint": "Check the server log for the underlying error.",
        },
        500,
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=jsonable_encoder(exc.payload()),
        )

    @app.exception_handler(PaperFlowError)
    async def _paperflow_error(_request: Request, exc: PaperFlowError) -> JSONResponse:
        body, status_code = payload_for_exception(exc)
        return JSONResponse(status_code=status_code, content=jsonable_encoder(body))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=jsonable_encoder(
                {
                    "ok": False,
                    "error_code": "ERR_REQUEST_INVALID",
                    "message": "The request parameters are invalid.",
                    "hint": "Check the path and query parameters.",
                    "details": {
                        "errors": [
                            {"type": e["type"], "loc": e["loc"]} for e in exc.errors()
                        ] if _request.url.path.startswith("/api/agent/") else exc.errors()
                    },
                }
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "ERR_NOT_FOUND" if exc.status_code == 404 else "ERR_HTTP"
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={
                "ok": False,
                "error_code": code,
                "message": str(exc.detail),
                "hint": "",
            },
        )

    @app.exception_handler(Exception)
    async def _unexpected(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled web API error", exc_info=exc)
        body, status_code = payload_for_exception(exc)
        # ServerErrorMiddleware handles unhandled exceptions outside the local guard.
        response = JSONResponse(status_code=status_code, content=body)
        apply_response_headers(response)
        return response


__all__ = [
    "ApiError",
    "install_error_handlers",
    "payload_for_exception",
    "status_for_code",
]

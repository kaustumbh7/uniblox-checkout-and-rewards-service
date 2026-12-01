import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# PostgreSQL error codes: lock_not_available (lock_timeout hit) and deadlock_detected.
RETRYABLE_SQLSTATES = {"55P03", "40P01"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def error_response(status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return JSONResponse(status_code=status, content=body)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    def api_error(request: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    def validation_error(request: Request, exc: RequestValidationError):
        errors = [{"field": ".".join(str(part) for part in e["loc"]), "message": e["msg"]}
                  for e in exc.errors()]
        return error_response(422, "VALIDATION_ERROR", "The request is invalid.", {"errors": errors})

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        codes = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}
        return error_response(exc.status_code, codes.get(exc.status_code, "HTTP_ERROR"), str(exc.detail))

    @app.exception_handler(OperationalError)
    def operational_error(request: Request, exc: OperationalError):
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if sqlstate in RETRYABLE_SQLSTATES:
            logger.warning("database busy, SQLSTATE %s", sqlstate, extra={"sqlstate": sqlstate})
            return error_response(503, "LOCK_TIMEOUT",
                                  "The resource is busy. Nothing was changed; retry the request.")
        logger.exception("database error", exc_info=exc)
        return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred.")

    # Not @app.exception_handler(Exception): Starlette runs that handler in its outermost
    # middleware, which sends the 500 and then re-raises the exception. uvicorn answers
    # the re-raise by closing the connection, so the client's next request on that
    # keep-alive connection failed with "connection reset by peer". Catching the
    # exception here returns the 500 like any other response and keeps the connection.
    @app.middleware("http")
    async def unexpected_error(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("unhandled error")
            return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred.")

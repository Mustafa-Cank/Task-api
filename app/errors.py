"""Error messages, error handlers and the error responses shown in the docs.

The API has two error shapes:
- 422 gives {"detail": [ {type, loc, msg, ctx?}, ... ]}
- every other error gives {"detail": "<message>"}
"""

import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

# messages used by the routes, the docs examples use the same ones
CREDENTIALS_ERROR = "Could not validate credentials"
TOKEN_EXPIRED = "Token has expired"
LOGIN_FAILED = "Incorrect email or password"
EMAIL_TAKEN = "Email is already registered"
TASK_NOT_FOUND = "Task not found"
INTERNAL_ERROR = "Internal server error"
CONTENT_TOO_LARGE = "Content Too Large"

# set in the request scope by the 500 handler, holds the error it logged
LOGGED_ERROR_KEY = "task_api.logged_error"

# the order the Allow header lists methods in
HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


# models, only used for the docs


class ErrorResponse(BaseModel):
    detail: str


class ValidationErrorDetail(BaseModel):
    type: str
    loc: list[str | int]
    msg: str
    # only sent when there is extra info, never sent as null.
    # pydantic does not check defaults, so None here only means "not sent"
    ctx: dict[str, str | int | float | bool | None] = Field(default=None)  # type: ignore[assignment]


class ValidationErrorResponse(BaseModel):
    detail: list[ValidationErrorDetail]


# error responses for the docs, routes combine them with |


def doc_response(description: str, model: type[BaseModel], examples: dict[str, Any]) -> dict:
    return {
        "model": model,
        "description": description,
        "content": {
            "application/json": {
                "examples": {name: {"value": value} for name, value in examples.items()}
            }
        },
    }


BEARER_HEADER = {"WWW-Authenticate": {"description": "Always Bearer", "schema": {"type": "string"}}}

UNAUTHORIZED = {
    401: {
        **doc_response(
            "Missing, invalid or expired token",
            ErrorResponse,
            {
                "invalid token": {"detail": CREDENTIALS_ERROR},
                "expired token": {"detail": TOKEN_EXPIRED},
            },
        ),
        "headers": BEARER_HEADER,
    }
}

BAD_LOGIN = {
    401: {
        **doc_response(
            "Wrong email or password", ErrorResponse, {"wrong login": {"detail": LOGIN_FAILED}}
        ),
        "headers": BEARER_HEADER,
    }
}

NOT_FOUND = {
    404: doc_response(
        "The task does not exist or belongs to someone else",
        ErrorResponse,
        {"not found": {"detail": TASK_NOT_FOUND}},
    )
}

CONFLICT = {
    409: doc_response(
        "The email is already registered", ErrorResponse, {"email taken": {"detail": EMAIL_TAKEN}}
    )
}


def invalid_input(**examples: dict) -> dict:
    """422 docs entry, each example is one error from the detail list."""
    return {
        422: doc_response(
            "The request did not pass validation",
            ValidationErrorResponse,
            {name.replace("_", " "): {"detail": [error]} for name, error in examples.items()},
        )
    }


# handlers


class AsciiJSONResponse(JSONResponse):
    # escapes every non ascii character, so a broken one (like a lone
    # surrogate) can't crash the utf-8 encoding of the body
    def render(self, content: Any) -> bytes:
        return json.dumps(content, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def clean_error(error: dict) -> dict:
    # same shape as fastapi's default, but without "input",
    # which could send the password back to the client
    cleaned = {"type": error["type"], "loc": error["loc"], "msg": error["msg"]}
    if error.get("ctx"):
        # ctx can hold exception objects, turn those into text
        cleaned["ctx"] = {
            key: value if isinstance(value, str | int | float | bool | None) else str(value)
            for key, value in error["ctx"].items()
        }
    return cleaned


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [clean_error(error) for error in exc.errors()]
    return AsciiJSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


def allowed_methods(request: Request) -> list[str]:
    # try every method on the same path and keep the ones a route accepts.
    # a catch-all Mount would match every method, so Allow would list them all
    routes = request.app.router.routes
    allowed = []
    for method in HTTP_METHODS:
        scope = {**request.scope, "method": method}
        if any(route.matches(scope)[0] == Match.FULL for route in routes):
            allowed.append(method)
    return allowed


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> Response:
    # starlette only lists the methods of the first route that matched the path,
    # so PUT /tasks/1 said "Allow: GET". build the full list here
    if exc.status_code == 405:
        headers = {**(exc.headers or {}), "Allow": ", ".join(allowed_methods(request))}
        exc = StarletteHTTPException(405, exc.detail, headers)
    # fastapi's handler gives {"detail": "<message>"}
    return await http_exception_handler(request, exc)


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # only method and path are logged, never the body, query or headers,
    # so no passwords or tokens end up in the logs
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    # mark it as logged, so LoggedErrorFilter can stop it from being logged again
    request.scope[LOGGED_ERROR_KEY] = exc
    return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR})


class ContentLengthLimit:
    """Sends a JSON 413 when the Content-Length header is over the limit.

    fastapi's max_body_size catches this case too, but answers in plain text.
    Bodies without a Content-Length are left to max_body_size.
    It runs outside the 500 handler, so it must never raise. Keep it simple.
    """

    def __init__(self, app: ASGIApp, max_body_size: int | None) -> None:
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self.max_body_size is not None:
            length = Headers(scope=scope).get("content-length")
            try:
                too_large = length is not None and int(length) > self.max_body_size
            except ValueError:
                # not a number, the server or max_body_size deals with it
                too_large = False
            if too_large:
                response = JSONResponse({"detail": CONTENT_TOO_LARGE}, status_code=413)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class LoggedErrorFilter:
    """Stops an error that the 500 handler already logged from going further.

    After our handler logs the error and sends the 500, starlette raises the
    same error again, so uvicorn would log the whole traceback a second time
    ("Exception in ASGI application") and close the connection.
    Only errors that were logged and whose response was sent in full are stopped.
    Anything else is passed on as before, for example when a response broke
    halfway, uvicorn still has to close that connection.
    Like ContentLengthLimit it runs outside the 500 handler, so it must never
    raise an error of its own.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response_done = False

        async def send_and_watch(message: Message) -> None:
            nonlocal response_done
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body"):
                response_done = True

        try:
            await self.app(scope, receive, send_and_watch)
        except Exception as exc:
            # pop, so the scope and the error don't keep each other alive
            logged = scope.pop(LOGGED_ERROR_KEY, None) is exc
            if not (logged and response_done):
                raise


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    # starlette runs this one for any other exception, then raises it again.
    # LoggedErrorFilter (added in app.main) stops that second copy
    app.add_exception_handler(Exception, unhandled_error_handler)

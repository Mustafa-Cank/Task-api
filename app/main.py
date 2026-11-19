from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.types import ASGIApp

from app.config import get_settings
from app.errors import ContentLengthLimit, LoggedErrorFilter, add_error_handlers
from app.routers import auth, tasks
from app.security import dummy_hash


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # load settings now so a bad or missing SECRET_KEY stops the app at startup
    get_settings()
    # make the dummy hash now so the first unknown-email login is not slower
    dummy_hash()
    yield


# biggest request body we accept, in bytes
MAX_BODY_SIZE = 1024 * 1024


class TaskAPI(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # the Content-Length check has to sit outside fastapi's own body limit,
        # which would answer with plain text instead of JSON.
        # the filter is outermost, so it sees errors after the 500 was sent
        app = ContentLengthLimit(super().build_middleware_stack(), self.max_body_size)
        return LoggedErrorFilter(app)


DESCRIPTION = """REST API for tracking personal tasks, with JWT login.

Errors come in two shapes:

- **422** (the request did not pass validation) returns a list,
  `{"detail": [{"type": ..., "loc": [...], "msg": ..., "ctx": {...}}]}`.
  `ctx` is only there when the error has extra info. The rejected input is never sent back.
- **Every other error** (400, 401, 404, 405, 409, 413, 500, ...) returns one message,
  `{"detail": "<message>"}`.

A body that can't be parsed at all (for example invalid UTF-8 or JSON nested too deep)
gives 400. A body over 1 MB gives 413 `{"detail": "Content Too Large"}`.
Requests the server itself rejects as malformed HTTP (for example a bad Content-Length)
get a plain-text 400 from the server before they reach the app.
"""

app = TaskAPI(
    title="Task API",
    description=DESCRIPTION,
    version="0.1.0",
    lifespan=lifespan,
    max_body_size=MAX_BODY_SIZE,
    # debug pages would show tracebacks to the client
    debug=False,
)
add_error_handlers(app)

app.include_router(auth.router)
app.include_router(tasks.router)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.routers import auth, tasks
from app.security import dummy_hash


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # load settings now so a bad or missing SECRET_KEY stops the app at startup
    get_settings()
    # make the dummy hash now so the first unknown-email login is not slower
    dummy_hash()
    yield


app = FastAPI(
    title="Task API",
    description="REST API for tracking personal tasks, with JWT login.",
    version="0.1.0",
    lifespan=lifespan,
)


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


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [clean_error(error) for error in exc.errors()]
    return AsciiJSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


app.include_router(auth.router)
app.include_router(tasks.router)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}

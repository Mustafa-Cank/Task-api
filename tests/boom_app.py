"""The real app with one broken route, test_logging runs it under uvicorn."""

from app.main import app


@app.get("/boom", include_in_schema=False)
def boom():
    raise RuntimeError("broken on purpose")

import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tests.conftest import TEST_SECRET_KEY

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_CONFIG = PROJECT_ROOT / "docker" / "logging.json"

# e.g. "2026-11-19 10:15:02,123 ERROR [app.errors] Unhandled error on GET /boom"
LINE_START = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} [A-Z]+ \[[\w.]+\] "


def log_format() -> str:
    return json.loads(LOG_CONFIG.read_text())["formatters"]["default"]["format"]


def test_format_has_time_level_and_logger():
    record = logging.LogRecord("app.errors", logging.ERROR, __file__, 1, "Unhandled", None, None)
    line = logging.Formatter(log_format()).format(record)
    assert re.fullmatch(LINE_START + "Unhandled", line)
    assert " ERROR [app.errors] " in line


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


@pytest.fixture
def server(tmp_path):
    """Start uvicorn with the real log config, like the start script does."""
    port = free_port()
    log_file = tmp_path / "server.log"
    env = {
        **os.environ,
        "SECRET_KEY": TEST_SECRET_KEY,
        "DATABASE_URL": f"sqlite:///{tmp_path / 'server.db'}",
        "PYTHONUNBUFFERED": "1",
    }
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "tests.boom_app:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-config",
        str(LOG_CONFIG),
    ]
    with open(log_file, "w") as output:
        process = subprocess.Popen(
            command, cwd=PROJECT_ROOT, env=env, stdout=output, stderr=subprocess.STDOUT
        )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                if get(f"{base_url}/health")[0] == 200:
                    break
            except OSError:
                pass
            assert process.poll() is None, log_file.read_text()
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.2)
        yield base_url, log_file
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_error_is_logged_once_under_uvicorn(server):
    base_url, log_file = server
    status, body = get(f"{base_url}/boom")
    assert status == 500
    assert json.loads(body) == {"detail": "Internal server error"}

    # the server keeps the connection usable and still answers
    assert get(f"{base_url}/health")[0] == 200
    # give the log a moment to reach the file
    time.sleep(0.5)
    log = log_file.read_text()

    # our line, with time and level, and the traceback only once
    assert len(re.findall(LINE_START + "Unhandled error on GET /boom$", log, re.M)) == 1
    assert re.search(r" ERROR \[app\.errors\] Unhandled error on GET /boom$", log, re.M)
    assert log.count("Traceback (most recent call last)") == 1
    assert "RuntimeError: broken on purpose" in log
    # uvicorn's own copy of the same error is gone
    assert "Exception in ASGI application" not in log
    # uvicorn's lines use the same format
    assert re.search(LINE_START + "Application startup complete", log)
    assert re.search(r" INFO \[uvicorn\.access\] .*\"GET /boom HTTP/1\.1\" 500", log)

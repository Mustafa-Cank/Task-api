import logging
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import errors as errors_module
from app.config import get_settings
from app.errors import (
    INTERNAL_ERROR,
    ErrorResponse,
    ValidationErrorResponse,
    add_error_handlers,
)
from app.main import MAX_BODY_SIZE, TaskAPI, app
from app.models import Task
from app.routers import auth as auth_router
from app.routers import tasks as tasks_router

JSON = {"Content-Type": "application/json"}
VALIDATION_KEYS = {"type", "loc", "msg", "ctx"}


def assert_message_error(response, status_code: int, detail: str | None = None):
    # every error except 422 is {"detail": "<message>"}
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"detail"}
    assert isinstance(body["detail"], str)
    ErrorResponse.model_validate(body)
    if detail is not None:
        assert body["detail"] == detail


def assert_validation_error(response) -> list[dict]:
    # 422 is {"detail": [ {type, loc, msg, ctx?}, ... ]}
    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"detail"}
    assert isinstance(body["detail"], list)
    assert body["detail"]
    for error in body["detail"]:
        assert {"type", "loc", "msg"} <= set(error) <= VALIDATION_KEYS
    ValidationErrorResponse.model_validate(body)
    return body["detail"]


def expired_token() -> str:
    past = datetime.now(UTC) - timedelta(minutes=1)
    payload = {"sub": "1", "iat": past - timedelta(minutes=30), "exp": past}
    return jwt.encode(payload, get_settings().secret_key, algorithm="HS256")


# framework cases


@pytest.mark.parametrize("url", ["/nope", "/tasks/1/extra", "/auth"])
def test_unknown_route_is_404(client, url):
    assert_message_error(client.get(url), 404, "Not Found")


@pytest.mark.parametrize(
    "method, url, allow",
    [
        ("put", "/tasks/1", "GET, PATCH, DELETE"),
        ("post", "/tasks/1", "GET, PATCH, DELETE"),
        ("put", "/tasks", "GET, POST"),
        ("delete", "/tasks", "GET, POST"),
        ("post", "/health", "GET"),
        ("get", "/auth/register", "POST"),
        ("get", "/auth/login", "POST"),
        ("delete", "/auth/me", "GET"),
        ("post", "/docs", "GET, HEAD"),
    ],
)
def test_wrong_method_is_405_with_every_allowed_method(client, method, url, allow):
    response = client.request(method, url)
    assert_message_error(response, 405, "Method Not Allowed")
    assert response.headers["Allow"] == allow


def test_methods_in_allow_header_really_work(client, auth_headers):
    task_id = client.post("/tasks", json={"title": "x"}, headers=auth_headers).json()["id"]
    allow = client.put(f"/tasks/{task_id}").headers["Allow"]
    # GET, PATCH, DELETE, in that order so delete comes last
    for method in allow.split(", "):
        kwargs = {"json": {}} if method == "PATCH" else {}
        response = client.request(method, f"/tasks/{task_id}", headers=auth_headers, **kwargs)
        assert response.status_code in (200, 204), method


def test_malformed_json_is_422(client):
    response = client.post("/auth/register", content=b'{"email": ', headers=JSON)
    errors = assert_validation_error(response)
    assert errors[0]["type"] == "json_invalid"
    assert errors[0]["loc"][0] == "body"


def test_malformed_json_on_tasks_is_422(client, auth_headers):
    response = client.post("/tasks", content=b"{title}", headers={**auth_headers, **JSON})
    assert assert_validation_error(response)[0]["type"] == "json_invalid"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"content": b"email=ali@example.com", "headers": {"Content-Type": "text/plain"}},
        {"data": {"email": "ali@example.com", "password": "secret-pass-1"}},
        {"content": b"", "headers": JSON},
    ],
)
def test_register_with_wrong_content_type_is_422(client, kwargs):
    assert_validation_error(client.post("/auth/register", **kwargs))


def test_login_with_json_body_is_422(client, make_user):
    make_user()
    response = client.post(
        "/auth/login", json={"username": "ali@example.com", "password": "secret-pass-1"}
    )
    errors = assert_validation_error(response)
    assert {tuple(error["loc"]) for error in errors} == {("body", "username"), ("body", "password")}
    assert all(error["type"] == "missing" for error in errors)


def test_health_is_200(client):
    assert client.get("/health").status_code == 200


# the documented examples are what the api really sends


def doc_example(client, method: str, path: str, status_code: int, name: str):
    schema = client.get("/openapi.json").json()
    response = schema["paths"][path][method]["responses"][str(status_code)]
    return response["content"]["application/json"]["examples"][name]["value"]


@pytest.mark.parametrize(
    "method, path, url, kwargs, status_code, name",
    [
        (
            "post",
            "/auth/register",
            "/auth/register",
            {"json": {"email": "ali@example.com", "password": "secret-pass-1"}},
            409,
            "email taken",
        ),
        (
            "post",
            "/auth/register",
            "/auth/register",
            {"json": {"email": "new@example.com", "password": "1234567"}},
            422,
            "password too short",
        ),
        (
            "post",
            "/auth/login",
            "/auth/login",
            {"data": {"username": "ali@example.com", "password": "wrong-pass"}},
            401,
            "wrong login",
        ),
        (
            "post",
            "/auth/login",
            "/auth/login",
            {"data": {"username": "ali@example.com"}},
            422,
            "missing password",
        ),
        ("post", "/tasks", "/tasks", {"json": {}}, 422, "missing title"),
        ("get", "/tasks", "/tasks?limit=101", {}, 422, "limit too big"),
        ("get", "/tasks", "/tasks?status=todo&status=done", {}, 422, "repeated parameter"),
        ("get", "/tasks/{task_id}", "/tasks/999", {}, 404, "not found"),
        ("get", "/tasks/{task_id}", "/tasks/abc", {}, 422, "id not a number"),
        ("patch", "/tasks/{task_id}", "/tasks/999", {"json": {}}, 404, "not found"),
        ("patch", "/tasks/{task_id}", "/tasks/abc", {"json": {}}, 422, "id not a number"),
        ("patch", "/tasks/{task_id}", "/tasks/1", {"json": {"status": "x"}}, 422, "bad status"),
        ("delete", "/tasks/{task_id}", "/tasks/999", {}, 404, "not found"),
        ("delete", "/tasks/{task_id}", "/tasks/abc", {}, 422, "id not a number"),
    ],
)
def test_documented_example_is_the_real_response(
    client, auth_headers, method, path, url, kwargs, status_code, name
):
    headers = {} if path.startswith("/auth/") else auth_headers
    response = client.request(method, url, headers=headers, **kwargs)
    assert response.status_code == status_code, response.text
    assert response.json() == doc_example(client, method, path, status_code, name)
    if status_code == 422:
        assert_validation_error(response)
    else:
        assert_message_error(response, status_code)


PROTECTED = [
    ("get", "/auth/me", "/auth/me"),
    ("post", "/tasks", "/tasks"),
    ("get", "/tasks", "/tasks"),
    ("get", "/tasks/{task_id}", "/tasks/1"),
    ("patch", "/tasks/{task_id}", "/tasks/1"),
    ("delete", "/tasks/{task_id}", "/tasks/1"),
]


def request_protected(client, method, url, headers):
    kwargs = {"json": {"title": "x"}} if method in ("post", "patch") else {}
    response = client.request(method, url, headers=headers, **kwargs)
    assert_message_error(response, 401)
    assert response.headers["WWW-Authenticate"] == "Bearer"
    return response


@pytest.mark.parametrize("method, path, url", PROTECTED)
def test_no_token_gives_the_documented_401(client, method, path, url):
    response = request_protected(client, method, url, {})
    assert response.json() == doc_example(client, method, path, 401, "invalid token")


def test_bad_tokens_give_the_documented_401(client):
    junk = {"Authorization": "Bearer not.a.token"}
    expired = {"Authorization": f"Bearer {expired_token()}"}
    for method, path, url in PROTECTED:
        response = request_protected(client, method, url, junk)
        assert response.json() == doc_example(client, method, path, 401, "invalid token")
        response = request_protected(client, method, url, expired)
        assert response.json() == doc_example(client, method, path, 401, "expired token")


def test_huge_user_id_in_token_gives_401(client, auth_headers):
    # a signed token with an id too big for the database used to give a 500
    for sub in ["1" + "0" * 30, str(2**31), "0", "-1"]:
        payload = {"sub": sub, "exp": datetime.now(UTC) + timedelta(minutes=5)}
        token = jwt.encode(payload, get_settings().secret_key, algorithm="HS256")
        response = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert_message_error(response, 401, "Could not validate credentials")


# openapi

EXPECTED_ERRORS = {
    ("get", "/health"): set(),
    ("post", "/auth/register"): {"409", "422"},
    ("post", "/auth/login"): {"401", "422"},
    ("get", "/auth/me"): {"401"},
    ("post", "/tasks"): {"401", "422"},
    ("get", "/tasks"): {"401", "422"},
    ("get", "/tasks/{task_id}"): {"401", "404", "422"},
    ("patch", "/tasks/{task_id}"): {"401", "404", "422"},
    ("delete", "/tasks/{task_id}"): {"401", "404", "422"},
}


def api_operations(schema) -> dict:
    return {
        (method, path): operation
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
    }


def test_every_endpoint_is_checked(client):
    # a new endpoint has to be added to EXPECTED_ERRORS
    assert set(api_operations(client.get("/openapi.json").json())) == set(EXPECTED_ERRORS)


@pytest.mark.parametrize("operation_key", list(EXPECTED_ERRORS))
def test_endpoint_documents_its_errors(client, operation_key):
    operation = api_operations(client.get("/openapi.json").json())[operation_key]
    responses = operation["responses"]
    errors = {code for code in responses if code.startswith(("4", "5"))}
    assert errors == EXPECTED_ERRORS[operation_key]

    for code in errors:
        content = responses[code]["content"]["application/json"]
        model = "ValidationErrorResponse" if code == "422" else "ErrorResponse"
        assert content["schema"] == {"$ref": f"#/components/schemas/{model}"}
        assert content["examples"], code
        for example in content["examples"].values():
            detail = example["value"]["detail"]
            assert isinstance(detail, list if code == "422" else str)
        if code == "401":
            assert "WWW-Authenticate" in responses[code]["headers"]


def test_422_schema_matches_what_we_send(client):
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    # fastapi's default ones would show input and url
    assert "HTTPValidationError" not in schemas
    assert "ValidationError" not in schemas

    item = schemas["ValidationErrorDetail"]
    assert set(item["properties"]) == VALIDATION_KEYS
    assert item["required"] == ["type", "loc", "msg"]
    assert "input" not in str(item)
    assert "url" not in item["properties"]
    # ctx is left out when empty, it is never null itself
    assert item["properties"]["ctx"]["type"] == "object"
    assert "anyOf" not in item["properties"]["ctx"]

    response_schema = schemas["ValidationErrorResponse"]
    assert response_schema["properties"]["detail"]["items"] == {
        "$ref": "#/components/schemas/ValidationErrorDetail"
    }


def test_error_response_schema(client):
    schema = client.get("/openapi.json").json()["components"]["schemas"]["ErrorResponse"]
    assert schema["properties"] == {"detail": {"type": "string", "title": "Detail"}}
    assert schema["required"] == ["detail"]


def test_create_documents_201_with_location(client):
    responses = client.get("/openapi.json").json()["paths"]["/tasks"]["post"]["responses"]
    assert "Location" in responses["201"]["headers"]
    assert responses["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TaskOut"
    }


def test_delete_documents_204_without_body(client):
    responses = client.get("/openapi.json").json()["paths"]["/tasks/{task_id}"]["delete"]
    assert "content" not in responses["responses"]["204"]


def test_description_explains_both_error_shapes(client):
    description = client.get("/openapi.json").json()["info"]["description"]
    assert '{"detail": [' in description
    assert '{"detail": "<message>"}' in description
    for code in ("400", "413", "422"):
        assert code in description


# unexpected errors


@pytest.fixture
def server_error_client(client):
    # our app no longer raises the error again (see LoggedErrorFilter), so the
    # flag is only a fallback: a broken filter then fails the checks below
    # instead of crashing the test
    return TestClient(app, raise_server_exceptions=False)


def test_debug_is_off():
    assert app.debug is False


def test_unexpected_error_gives_generic_500(server_error_client, auth_headers, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(tasks_router, "build_list_queries", broken)
    caplog.set_level(logging.ERROR, logger="app.errors")

    response = server_error_client.get("/tasks?status=todo", headers=auth_headers)
    assert_message_error(response, 500, INTERNAL_ERROR)
    assert "secret detail" not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" not in response.text

    records = [r for r in caplog.records if r.name == "app.errors"]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "Unhandled error on GET /tasks"
    assert isinstance(record.exc_info[1], RuntimeError)
    assert "Traceback" in caplog.text
    assert "secret detail" in caplog.text
    # the token and the query string are not logged
    token = auth_headers["Authorization"].split()[1]
    assert token not in caplog.text
    assert "status=todo" not in caplog.text


def test_unexpected_error_does_not_log_the_password(server_error_client, monkeypatch, caplog):
    def broken(password):
        raise RuntimeError("hashing failed")

    monkeypatch.setattr(auth_router, "hash_password", broken)
    caplog.set_level(logging.ERROR, logger="app.errors")

    password = "My-very-private-pw"
    response = server_error_client.post(
        "/auth/register", json={"email": "ali@example.com", "password": password}
    )
    assert_message_error(response, 500, INTERNAL_ERROR)
    assert "Unhandled error on POST /auth/register" in caplog.text
    assert password not in caplog.text
    assert password not in response.text


def test_handler_works_on_any_route(caplog):
    # a small separate app, so the real one gets no extra route
    small_app = FastAPI()
    add_error_handlers(small_app)

    @small_app.get("/boom")
    def boom():
        raise ValueError("secret detail")

    caplog.set_level(logging.ERROR, logger="app.errors")
    response = TestClient(small_app, raise_server_exceptions=False).get("/boom")
    assert_message_error(response, 500, INTERNAL_ERROR)
    assert "secret detail" not in response.text
    assert "Unhandled error on GET /boom" in caplog.text


def test_logged_error_is_not_raised_again(client, monkeypatch, caplog):
    # the normal client raises any error that reaches the server. the handler
    # already logged this one, so the server must not get it (and log it) again
    monkeypatch.setattr(auth_router, "hash_password", lambda password: 1 / 0)
    caplog.set_level(logging.ERROR)

    response = client.post(
        "/auth/register", json={"email": "ali@example.com", "password": "12345678"}
    )
    assert_message_error(response, 500, INTERNAL_ERROR)
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert errors[0].name == "app.errors"
    assert isinstance(errors[0].exc_info[1], ZeroDivisionError)


def test_error_the_handler_did_not_log_is_raised(client, monkeypatch):
    # if the handler itself fails, nothing was logged, so the server has to see it
    def broken_log(*args, **kwargs):
        raise RuntimeError("logging failed")

    monkeypatch.setattr(errors_module.logger, "exception", broken_log)
    monkeypatch.setattr(auth_router, "hash_password", lambda password: 1 / 0)
    with pytest.raises(RuntimeError, match="logging failed"):
        client.post("/auth/register", json={"email": "ali@example.com", "password": "12345678"})


def test_error_in_a_half_sent_response_is_raised(caplog):
    # the 500 can't be sent any more, so the server must see the error and
    # close the connection, even though our handler logged it
    small_app = TaskAPI()
    add_error_handlers(small_app)

    @small_app.get("/stream")
    def stream():
        def chunks():
            yield b"first part"
            raise RuntimeError("stream broke")

        return StreamingResponse(chunks())

    caplog.set_level(logging.ERROR, logger="app.errors")
    with pytest.raises(RuntimeError, match="stream broke"):
        TestClient(small_app).get("/stream")
    assert "Unhandled error on GET /stream" in caplog.text


@pytest.mark.parametrize(
    "method, url, kwargs, status_code",
    [
        ("get", "/nope", {}, 404),
        ("put", "/tasks/1", {}, 405),
        ("get", "/auth/me", {}, 401),
        ("get", "/tasks/999", "auth", 404),
        ("post", "/auth/register", {"json": {}}, 422),
    ],
)
def test_normal_errors_are_not_caught_as_500(
    server_error_client, auth_headers, caplog, method, url, kwargs, status_code
):
    caplog.set_level(logging.ERROR, logger="app.errors")
    if kwargs == "auth":
        kwargs = {"headers": auth_headers}
    response = server_error_client.request(method, url, **kwargs)
    assert response.status_code == status_code
    assert not [r for r in caplog.records if r.name == "app.errors"]


def database_error(*args, **kwargs):
    raise OperationalError("SELECT 1", {"password": "secret detail"}, Exception("disk I/O error"))


@pytest.mark.parametrize(
    "session_method, method, url, kwargs",
    [
        ("commit", "post", "/tasks", {"json": {"title": "x"}}),
        ("scalar", "get", "/tasks/1", {}),
        ("scalars", "get", "/tasks", {}),
        # get is used by get_current_user, so this fails inside a dependency
        ("get", "get", "/auth/me", {}),
    ],
)
def test_database_error_gives_generic_500(
    server_error_client, auth_headers, monkeypatch, caplog, session_method, method, url, kwargs
):
    # the user is made first, then the session starts failing
    monkeypatch.setattr(Session, session_method, database_error)
    caplog.set_level(logging.ERROR, logger="app.errors")

    response = server_error_client.request(method, url, headers=auth_headers, **kwargs)
    assert_message_error(response, 500, INTERNAL_ERROR)
    for text in ("disk I/O", "secret detail", "SELECT", "OperationalError", "Traceback"):
        assert text not in response.text
    assert f"Unhandled error on {method.upper()} {url}" in caplog.text
    assert "OperationalError" in caplog.text


def test_real_database_error_does_not_log_the_data(
    server_error_client, auth_headers, engine, caplog
):
    # a real sql error this time: the table is gone
    Task.__table__.drop(engine)
    caplog.set_level(logging.ERROR, logger="app.errors")

    title, description = "my-private-title-7731", "my-secret-notes-4410"
    response = server_error_client.post(
        "/tasks", json={"title": title, "description": description}, headers=auth_headers
    )
    assert_message_error(response, 500, INTERNAL_ERROR)
    assert "Unhandled error on POST /tasks" in caplog.text
    # the database's own message, sqlite and postgres say it differently
    if engine.dialect.name == "postgresql":
        assert 'relation "tasks" does not exist' in caplog.text
    else:
        assert "no such table: tasks" in caplog.text
    assert title not in caplog.text
    assert description not in caplog.text
    assert "hidden due to hide_parameters" in caplog.text


# body that can't be parsed, body too big


@pytest.mark.parametrize(
    "url, content, content_type",
    [
        ("/tasks", b'{"title": "\xff"}', "application/json"),
        # deeper than the json parser allows on any system (windows and linux differ)
        ("/tasks", b"[" * 100_000 + b"]" * 100_000, "application/json"),
        ("/auth/login", b"x", "multipart/form-data"),
    ],
)
def test_unparsable_body_is_400(client, auth_headers, url, content, content_type):
    headers = {**auth_headers, "Content-Type": content_type}
    response = client.post(url, content=content, headers=headers)
    assert_message_error(response, 400)


def body_of_size(size: int) -> bytes:
    # a json body of exactly this many bytes, the title is too long on purpose
    empty = b'{"title": ""}'
    return b'{"title": "' + b"a" * (size - len(empty)) + b'"}'


def test_body_at_the_limit_is_read(client, auth_headers):
    body = body_of_size(MAX_BODY_SIZE)
    assert len(body) == MAX_BODY_SIZE
    response = client.post("/tasks", content=body, headers={**auth_headers, **JSON})
    errors = assert_validation_error(response)
    assert errors[0]["type"] == "string_too_long"


def test_content_length_over_the_limit_is_413(client, auth_headers):
    body = body_of_size(MAX_BODY_SIZE + 1)
    response = client.post("/tasks", content=body, headers={**auth_headers, **JSON})
    assert_message_error(response, 413, "Content Too Large")
    assert response.headers["Content-Type"] == "application/json"


def test_content_length_over_the_limit_is_413_on_any_route(client):
    # checked before the route runs, even if it never reads the body
    response = client.get("/health", headers={"Content-Length": str(MAX_BODY_SIZE + 1)})
    assert_message_error(response, 413, "Content Too Large")


def test_chunked_body_over_the_limit_is_413(client, auth_headers):
    def chunks():
        # no Content-Length, so only the bytes read are counted
        for _ in range(11):
            yield b"a" * 100_000

    response = client.post("/tasks", content=chunks(), headers={**auth_headers, **JSON})
    assert_message_error(response, 413, "Content Too Large")
    assert response.headers["Content-Type"] == "application/json"


@pytest.mark.parametrize("value", ["abc", "-5", "1, 2", "9" * 5000, b"\xb2"])
def test_bad_content_length_header_is_not_a_500(client, value):
    response = client.get("/health", headers={"Content-Length": value})
    assert response.status_code == 200

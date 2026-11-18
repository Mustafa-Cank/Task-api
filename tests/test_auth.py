import unicodedata
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import deps
from app.config import get_settings
from app.deps import get_db
from app.main import app
from app.models import User
from app.routers import auth as auth_router
from app.security import create_access_token, verify_password

PASSWORD = "secret-pass-1"


# these return the raw response, so tests can check failures too
def register_user(client, email="ali@example.com", password=PASSWORD):
    return client.post("/auth/register", json={"email": email, "password": password})


def login_user(client, email="ali@example.com", password=PASSWORD):
    return client.post("/auth/login", data={"username": email, "password": password})


def make_token(payload: dict, key: str | None = None, algorithm: str = "HS256") -> str:
    settings = get_settings()
    return jwt.encode(payload, key or settings.secret_key, algorithm=algorithm)


def future() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=5)


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# register


def test_register_returns_user_without_password(client, db):
    response = register_user(client)
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "email", "created_at"}
    assert body["email"] == "ali@example.com"
    assert PASSWORD not in response.text

    user = db.scalars(select(User)).one()
    assert user.hashed_password != PASSWORD
    assert verify_password(PASSWORD, user.hashed_password)


def test_register_stores_email_lowercased(client, db):
    response = register_user(client, email="  Ali@Example.COM ")
    assert response.status_code == 201
    assert response.json()["email"] == "ali@example.com"
    assert db.scalars(select(User.email)).one() == "ali@example.com"


def test_decomposed_unicode_email_can_log_in(client):
    # "é" written as "e" plus an accent mark, it is saved in the short NFC form
    email = unicodedata.normalize("NFD", "José@example.com")
    response = register_user(client, email=email)
    assert response.status_code == 201
    assert response.json()["email"] == unicodedata.normalize("NFC", "josé@example.com")
    assert login_user(client, email=email).status_code == 200
    assert login_user(client, email="JOSÉ@example.com").status_code == 200


def test_register_with_display_name_is_rejected(client):
    response = register_user(client, email="Ali Veli <ali@example.com>")
    assert response.status_code == 422


def test_register_same_email_other_case_is_conflict(client):
    assert register_user(client, email="Ali@Example.com").status_code == 201
    response = register_user(client, email="ali@example.com")
    assert response.status_code == 409


def test_register_duplicate_email(client):
    register_user(client)
    response = register_user(client)
    assert response.status_code == 409
    assert response.json() == {"detail": "Email is already registered"}


def test_register_race_on_commit_gives_conflict(client, monkeypatch):
    # pretend the first check saw nothing, so the unique index has to catch it
    register_user(client)
    monkeypatch.setattr(auth_router, "get_user_by_email", lambda db, email: None)
    response = register_user(client)
    assert response.status_code == 409
    assert response.json() == {"detail": "Email is already registered"}


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "ali@example.com"},
        {"email": 12345, "password": PASSWORD},
        {"password": PASSWORD},
        {},
        {"email": "ali@example.com", "password": "short"},
        {"email": "ali@example.com", "password": "a" * 73},
        {"email": "ali@example.com", "password": "ğ" * 40},  # 80 bytes
        {"email": "a" * 250 + "@example.com", "password": PASSWORD},
    ],
)
def test_register_invalid_input(client, payload):
    response = client.post("/auth/register", json=payload)
    assert response.status_code == 422
    assert "detail" in response.json()


@pytest.mark.parametrize(
    "raw_body",
    [
        # raw bytes, so the lone surrogate reaches the server as written
        rb'{"email": "\ud800@example.com", "password": "secret-pass-1"}',
        rb'{"email": "ali@example.com", "password": "abcdefgh\ud800"}',
        rb'{"email": "ali@example.com", "x\ud800": "\ud800"}',
    ],
)
def test_lone_surrogate_gives_422_not_500(client, raw_body):
    response = client.post(
        "/auth/register", content=raw_body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["detail"]


def test_422_does_not_echo_the_password(client):
    response = register_user(client, password="Tiny-pw")
    assert response.status_code == 422
    assert "Tiny-pw" not in response.text
    error = response.json()["detail"][0]
    assert "input" not in error
    assert error["loc"] == ["body", "password"]
    assert error["type"] == "string_too_short"
    assert error["msg"]
    assert error["ctx"] == {"min_length": 8}


def test_422_keeps_loc_and_msg(client):
    response = client.post("/auth/register", json={"email": "not-an-email"})
    assert response.status_code == 422
    errors = response.json()["detail"]
    assert {tuple(e["loc"]) for e in errors} == {("body", "email"), ("body", "password")}
    assert all(e["msg"] and e["type"] for e in errors)
    assert all("input" not in e for e in errors)


def test_422_turns_exception_ctx_into_text(client):
    # a custom ValueError puts the exception object itself in ctx
    response = register_user(client, password="a" * 73)
    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["ctx"] == {"error": "password must be at most 72 bytes"}


def test_register_password_limit_is_in_bytes(client):
    # 30 x "ğ" is 30 characters but 60 bytes, still under the limit
    response = register_user(client, password="ğ" * 30)
    assert response.status_code == 201
    assert login_user(client, password="ğ" * 30).status_code == 200


def test_register_password_of_exactly_72_bytes(client):
    assert register_user(client, password="a" * 72).status_code == 201


# login


def test_login_returns_token(client):
    register_user(client)
    response = login_user(client)
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]


def test_login_token_has_expected_claims(client, db):
    register_user(client)
    token = login_user(client).json()["access_token"]
    payload = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    user = db.scalars(select(User)).one()
    assert payload["sub"] == str(user.id)
    minutes = get_settings().access_token_expire_minutes
    assert payload["exp"] - payload["iat"] == minutes * 60


def test_login_with_uppercase_email(client):
    register_user(client)
    assert login_user(client, email="  ALI@EXAMPLE.COM ").status_code == 200


def test_login_wrong_password(client):
    register_user(client)
    response = login_user(client, password="wrong-password")
    assert response.status_code == 401
    assert response.json() == {"detail": "Incorrect email or password"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_login_unknown_email_same_message(client):
    response = login_user(client, email="nobody@example.com")
    assert response.status_code == 401
    assert response.json() == {"detail": "Incorrect email or password"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_login_with_non_email_username(client):
    register_user(client)
    for username in ["ali", "Ali Veli <ali@example.com>", "a" * 300]:
        response = login_user(client, email=username)
        assert response.status_code == 401
        assert response.json() == {"detail": "Incorrect email or password"}


def test_login_unknown_email_still_checks_a_hash(client, monkeypatch):
    calls = []

    def spy(password, hashed):
        calls.append(hashed)
        return verify_password(password, hashed)

    monkeypatch.setattr(auth_router, "verify_password", spy)
    assert login_user(client, email="nobody@example.com").status_code == 401
    assert len(calls) == 1

    # a username that is not an email must also check the dummy hash
    calls.clear()
    assert login_user(client, email="ali").status_code == 401
    assert len(calls) == 1


def test_login_too_long_password_is_401_not_500(client):
    register_user(client)
    assert login_user(client, password="a" * 100).status_code == 401


@pytest.mark.parametrize("data", [{}, {"username": "ali@example.com"}, {"password": PASSWORD}])
def test_login_missing_fields(client, data):
    assert client.post("/auth/login", data=data).status_code == 422


# me


def test_me_with_valid_token(client, auth_headers):
    response = client.get("/auth/me", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["email"] == "ali@example.com"
    assert set(body) == {"id", "email", "created_at"}


def test_me_returns_the_right_user(client, make_user):
    make_user(email="ali@example.com")
    headers = make_user(email="ayse@example.com")
    assert client.get("/auth/me", headers=headers).json()["email"] == "ayse@example.com"


def assert_unauthorized(response):
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert "detail" in response.json()


def test_me_without_token(client):
    response = client.get("/auth/me")
    assert_unauthorized(response)
    assert response.json() == {"detail": "Could not validate credentials"}


def test_me_with_garbage_token(client):
    assert_unauthorized(client.get("/auth/me", headers=bearer("not.a.token")))


def test_me_with_token_from_other_key(client):
    register_user(client)
    token = make_token({"sub": "1", "exp": future()}, key="another-key-that-is-long-enough-123456")
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


def test_me_with_expired_token(client):
    register_user(client)
    past = datetime.now(UTC) - timedelta(minutes=1)
    token = make_token({"sub": "1", "iat": past - timedelta(minutes=30), "exp": past})
    response = client.get("/auth/me", headers=bearer(token))
    assert_unauthorized(response)
    assert response.json() == {"detail": "Token has expired"}


def test_me_with_alg_none_token(client):
    register_user(client)
    token = jwt.encode({"sub": "1", "exp": future()}, key=None, algorithm="none")
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


def test_me_with_other_algorithm(client):
    # HS384 with the right key is still refused, only HS256 is allowed
    register_user(client)
    token = make_token({"sub": "1", "exp": future()}, algorithm="HS384")
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


def test_me_token_without_sub(client):
    register_user(client)
    token = make_token({"exp": future()})
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


def test_me_token_without_exp(client):
    register_user(client)
    token = make_token({"sub": "1"})
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


@pytest.mark.parametrize("sub", ["abc", "1.5", ""])
def test_me_token_with_non_integer_sub(client, sub):
    register_user(client)
    token = make_token({"sub": sub, "exp": future()})
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


def test_me_token_with_number_sub(client):
    # sub must be a string, a plain number is refused
    register_user(client)
    token = make_token({"sub": 1, "exp": future()})
    assert_unauthorized(client.get("/auth/me", headers=bearer(token)))


def test_me_for_deleted_user(client, db, auth_headers):
    db.delete(db.scalars(select(User)).one())
    db.commit()
    assert_unauthorized(client.get("/auth/me", headers=auth_headers))


def test_create_access_token_works_with_me(client, db):
    register_user(client)
    user = db.scalars(select(User)).one()
    response = client.get("/auth/me", headers=bearer(create_access_token(user.id)))
    assert response.status_code == 200


# app


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_app_does_not_start_with_bad_secret_key(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("SECRET_KEY", "short")
    try:
        with pytest.raises(ValidationError, match="SECRET_KEY"):
            with TestClient(app):
                pass
    finally:
        get_settings.cache_clear()


class FakeSession:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_get_db_closes_the_session(monkeypatch):
    fake = FakeSession()
    monkeypatch.setattr(deps, "SessionLocal", lambda: fake)
    gen = get_db()
    assert next(gen) is fake
    with pytest.raises(StopIteration):
        next(gen)
    assert fake.closed


def test_get_db_closes_the_session_on_error(monkeypatch):
    fake = FakeSession()
    monkeypatch.setattr(deps, "SessionLocal", lambda: fake)
    gen = get_db()
    next(gen)
    with pytest.raises(RuntimeError):
        gen.throw(RuntimeError("request failed"))
    assert fake.closed


def test_get_db_uses_a_real_session():
    gen = get_db()
    assert isinstance(next(gen), Session)
    gen.close()


def test_openapi_has_password_flow(client):
    schema = client.get("/openapi.json").json()
    scheme = schema["components"]["securitySchemes"]["OAuth2PasswordBearer"]
    assert scheme["type"] == "oauth2"
    token_url = scheme["flows"]["password"]["tokenUrl"]
    # relative url, it must point at the login route
    assert token_url == "auth/login"
    assert "post" in schema["paths"]["/" + token_url]
    assert {"OAuth2PasswordBearer": []} in schema["paths"]["/auth/me"]["get"]["security"]

import os

# a test-only key, must be set before the app settings are imported
os.environ["SECRET_KEY"] = "test-secret-key-only-for-pytest-0123456789abcdef"

import pytest  # noqa: E402
from pwdlib import PasswordHash  # noqa: E402
from pwdlib.hashers.bcrypt import BcryptHasher  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app import security  # noqa: E402
from app.database import Base, make_engine  # noqa: E402

# bcrypt with cost 12 is slow on purpose, the tests use the lowest cost (4)
# so they run fast. test_security checks the real hasher still uses 12
security.password_hash = PasswordHash((BcryptHasher(rounds=4),))
security.dummy_hash.cache_clear()


@pytest.fixture
def engine():
    # fresh in-memory database for every test
    engine = make_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine) -> Session:
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.close()


@pytest.fixture
def client(engine):
    from fastapi.testclient import TestClient

    from app.deps import get_db
    from app.main import app

    testing_session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        session = testing_session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    # the with block runs the lifespan, like a real start
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
def make_user(client):
    """Register a user, log in and return the auth headers.

    Can be called more than once in a test to get a second user.
    """

    def _make_user(email="ali@example.com", password="secret-pass-1") -> dict:
        response = client.post("/auth/register", json={"email": email, "password": password})
        assert response.status_code == 201, response.text
        response = client.post("/auth/login", data={"username": email, "password": password})
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return _make_user


@pytest.fixture
def auth_headers(make_user) -> dict:
    return make_user()

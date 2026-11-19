import os
import uuid

# a test-only key, must be set before the app settings are imported
TEST_SECRET_KEY = "test-secret-key-only-for-pytest-0123456789abcdef"
os.environ["SECRET_KEY"] = TEST_SECRET_KEY

import pytest  # noqa: E402
from pwdlib import PasswordHash  # noqa: E402
from pwdlib.hashers.bcrypt import BcryptHasher  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app import security  # noqa: E402
from app.database import Base, make_engine  # noqa: E402

# set this to run the tests on postgres instead of in-memory sqlite, e.g.
# postgresql+psycopg://postgres@localhost:5432/tasks_test
# every table in that database is dropped, so never point it at real data
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
ON_POSTGRES = bool(TEST_DATABASE_URL)

# bcrypt with cost 12 is slow on purpose, the tests use the lowest cost (4)
# so they run fast. test_security checks the real hasher still uses 12
security.password_hash = PasswordHash((BcryptHasher(rounds=4),))
security.dummy_hash.cache_clear()


@pytest.fixture
def engine():
    if ON_POSTGRES:
        # empty tables for every test, dropped again at the end
        engine = make_engine(TEST_DATABASE_URL)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        yield engine
        Base.metadata.drop_all(engine)
    else:
        # fresh in-memory database for every test
        engine = make_engine("sqlite://", poolclass=StaticPool)
        Base.metadata.create_all(engine)
        yield engine
    engine.dispose()


@pytest.fixture
def migration_url(tmp_path):
    """An empty database for the migration tests, apart from the other tests."""
    if not ON_POSTGRES:
        yield f"sqlite:///{tmp_path / 'migrate.db'}"
        return

    # on postgres a new schema, and the url makes it the default for every connection
    schema = f"migrations_{uuid.uuid4().hex[:12]}"
    admin = make_engine(TEST_DATABASE_URL)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    url = make_url(TEST_DATABASE_URL).update_query_dict({"options": f"-csearch_path={schema}"})
    yield url.render_as_string(hide_password=False)
    with admin.begin() as conn:
        conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    admin.dispose()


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

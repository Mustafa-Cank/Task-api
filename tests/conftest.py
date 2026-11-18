import os

# a test-only key, must be set before the app settings are imported
os.environ["SECRET_KEY"] = "test-secret-key-only-for-pytest-0123456789abcdef"

import pytest  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.database import Base, make_engine  # noqa: E402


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

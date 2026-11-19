import os
import subprocess
import sys
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from app import models  # noqa: F401
from app.database import Base, make_engine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI = PROJECT_ROOT / "alembic.ini"


def alembic_config(url: str) -> Config:
    config = Config(str(ALEMBIC_INI))
    # configparser treats % as special, so double it
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def test_migrations_match_models(migration_url):
    command.upgrade(alembic_config(migration_url), "head")

    engine = make_engine(migration_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()

    # if this fails, a model changed without a new migration
    assert diff == []


def test_downgrade_removes_tables(migration_url):
    config = alembic_config(migration_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = make_engine(migration_url)
    tables = set(inspect(engine).get_table_names())
    engine.dispose()

    assert tables == {"alembic_version"}


def run_alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    # like the start script: a separate process, no SECRET_KEY, url from DATABASE_URL
    env = {k: v for k, v in os.environ.items() if k != "SECRET_KEY"}
    env["DATABASE_URL"] = url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def test_alembic_cli_runs_without_secret_key(migration_url):
    # migrations only need the database url, not the secret key
    result = run_alembic(migration_url, "upgrade", "head", "--sql")
    assert result.returncode == 0, result.stderr
    assert "CREATE TABLE" in result.stdout


def test_alembic_cli_upgrade_can_run_again(migration_url):
    # the docker container runs this on every start, the second time does nothing
    for _ in range(2):
        result = run_alembic(migration_url, "upgrade", "head")
        assert result.returncode == 0, result.stderr

    engine = make_engine(migration_url)
    tables = set(inspect(engine).get_table_names())
    engine.dispose()
    assert tables == {"alembic_version", "users", "tasks"}

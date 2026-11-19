from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

from app import models  # noqa: F401  (registers the tables on Base.metadata)
from app.config import DatabaseSettings
from app.database import Base, UTCDateTime, make_engine

config = context.config

if config.config_file_name is not None:
    # keep loggers that already exist (like app.errors) working, the default
    # would switch them off when migrations run inside the same process
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def get_url() -> str:
    # tests can pass their own url, otherwise use the app settings
    return config.get_main_option("sqlalchemy.url") or DatabaseSettings().database_url


def render_item(type_, obj, autogen_context):
    # write our UTCDateTime as a plain DateTime in new migration files
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(get_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        # batch mode is needed for ALTER TABLE on sqlite
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            render_item=render_item,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

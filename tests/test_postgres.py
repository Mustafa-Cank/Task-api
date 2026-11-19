"""Checks that only make sense on a real postgres database.

They run when TEST_DATABASE_URL is set (the postgres job in CI), and are skipped
on sqlite. The rest of the suite runs on both.
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from psycopg import errors as pg_errors
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.models import MAX_ID, Task, User
from app.routers.tasks import MAX_OFFSET, build_list_queries
from app.schemas import TaskSort
from tests.conftest import ON_POSTGRES

pytestmark = pytest.mark.skipif(not ON_POSTGRES, reason="needs TEST_DATABASE_URL (postgres)")


def make_user(db, email="ali@example.com"):
    user = User(email=email, hashed_password="not-a-real-hash")
    db.add(user)
    db.commit()
    return user


def test_columns_have_the_expected_types(db):
    rows = db.execute(
        text(
            "SELECT column_name, data_type, character_maximum_length "
            "FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'tasks'"
        )
    ).all()
    columns = {name: (data_type, length) for name, data_type, length in rows}
    assert columns["created_at"] == ("timestamp with time zone", None)
    assert columns["updated_at"] == ("timestamp with time zone", None)
    # plain text plus a check constraint, no native postgres enum
    assert columns["status"] == ("character varying", 20)
    assert columns["priority"] == ("character varying", 20)
    # postgres really checks these lengths, sqlite does not
    assert columns["title"] == ("character varying", 200)


def test_constraint_names_follow_the_naming_convention(db):
    names = db.scalars(
        text(
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid IN ('tasks'::regclass, 'users'::regclass)"
        )
    ).all()
    assert set(names) == {
        "pk_users",
        "pk_tasks",
        "fk_tasks_user_id_users",
        "ck_tasks_task_status",
        "ck_tasks_task_priority",
    }


def test_integrity_errors_come_from_the_right_rule(db):
    user = make_user(db)
    cases = [
        ("INSERT INTO users (email, hashed_password) VALUES ('ali@example.com', 'x')", {}),
        (
            "INSERT INTO tasks (user_id, title, status, priority) VALUES (999, 'x', 'todo', 'low')",
            {},
        ),
        (
            "INSERT INTO tasks (user_id, title, status, priority) "
            "VALUES (:uid, 'x', 'TODO', 'low')",
            {"uid": user.id},
        ),
    ]
    expected = [pg_errors.UniqueViolation, pg_errors.ForeignKeyViolation, pg_errors.CheckViolation]
    for (sql, params), error_class in zip(cases, expected, strict=True):
        with pytest.raises(IntegrityError) as info:
            db.execute(text(sql), params)
        assert isinstance(info.value.orig, error_class)
        db.rollback()


def test_driver_gives_aware_timestamps(db):
    # unlike sqlite, the raw value already has a timezone
    user = make_user(db)
    db.add(Task(title="x", owner=user))
    db.commit()

    raw = db.execute(text("SELECT created_at FROM tasks")).scalar_one()
    assert raw.tzinfo is not None
    db.expire_all()
    assert db.scalars(select(Task)).one().created_at.tzinfo is UTC


def test_other_session_timezone_still_gives_utc(engine):
    # a connection in +09:00 must store and return the same moment in UTC
    with engine.connect() as conn:
        conn.execute(text("SET TIME ZONE INTERVAL '+09:00' HOUR TO MINUTE"))
        db = Session(bind=conn)
        user = make_user(db)
        istanbul = timezone(timedelta(hours=3))
        db.add(Task(title="x", owner=user, created_at=datetime(2026, 5, 1, 15, 0, tzinfo=istanbul)))
        db.commit()
        db.expire_all()

        task = db.scalars(select(Task)).one()
        assert task.created_at == datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
        assert task.created_at.tzinfo is UTC
        # the database default now() is the same moment in any timezone
        assert abs(datetime.now(UTC) - task.updated_at) < timedelta(minutes=1)
        db.close()


def test_postgres_refuses_nul_in_text(db):
    # why the schemas reject control characters: here it would be a 500
    user = make_user(db)
    db.add(Task(title="a\x00b", owner=user))
    with pytest.raises(DataError):
        db.commit()


def test_nul_in_title_is_still_a_422(client, auth_headers):
    response = client.post("/tasks", json={"title": "a\x00b"}, headers=auth_headers)
    assert response.status_code == 422


@pytest.mark.parametrize("user_id", [MAX_ID + 1, 2**63])
def test_postgres_fails_on_ids_over_integer(db, user_id):
    # why the routes check MAX_ID before asking the database
    with pytest.raises(DataError) as info:
        db.get(User, user_id)
    assert isinstance(info.value.orig, pg_errors.NumericValueOutOfRange)


def test_biggest_id_is_fine(db):
    assert db.get(User, MAX_ID) is None


def test_huge_ids_in_the_api_are_404_not_500(client, auth_headers):
    for task_id in (MAX_ID, MAX_ID + 1, 2**63):
        response = client.get(f"/tasks/{task_id}", headers=auth_headers)
        assert response.status_code == 404


def list_page(db, user_id: int, offset: int) -> list:
    items, _ = build_list_queries(user_id, None, None, TaskSort.CREATED_AT, 20, offset)
    return db.scalars(items).all()


def test_offset_sizes(db):
    user = make_user(db)
    # sqlalchemy sends INTEGER for small offsets and BIGINT above that,
    # so our limit is safe and even a bit more would still work
    assert list_page(db, user.id, MAX_OFFSET) == []
    assert list_page(db, user.id, MAX_OFFSET + 1) == []
    with pytest.raises(DataError):
        list_page(db, user.id, 2**63)


def test_biggest_offset_in_the_api(client, auth_headers):
    response = client.get(f"/tasks?offset={MAX_OFFSET}", headers=auth_headers)
    assert response.status_code == 200
    assert client.get(f"/tasks?offset={MAX_OFFSET + 1}", headers=auth_headers).status_code == 422


def test_title_of_200_characters_fits_the_column(client, auth_headers):
    # postgres counts characters, not bytes, like the 200 limit in the schema
    title = "\u011f" * 200
    response = client.post("/tasks", json={"title": title}, headers=auth_headers)
    assert response.status_code == 201
    assert response.json()["title"] == title

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, StatementError

from app.database import UTCDateTime
from app.models import Task, TaskPriority, TaskStatus, User


def make_user(db, email="ali@example.com"):
    user = User(email=email, hashed_password="not-a-real-hash")
    db.add(user)
    db.commit()
    return user


def test_task_defaults(db):
    user = make_user(db)
    task = Task(title="Buy milk", owner=user)
    db.add(task)
    db.commit()

    assert task.id is not None
    assert task.status == TaskStatus.TODO
    assert task.priority == TaskPriority.MEDIUM
    assert task.description is None
    assert task.due_date is None
    assert task.created_at is not None
    assert task.updated_at is not None


def test_task_with_all_fields(db):
    user = make_user(db)
    db.add(
        Task(
            title="Write report",
            description="Q3 numbers",
            status=TaskStatus.DOING,
            priority=TaskPriority.HIGH,
            due_date=date(2026, 12, 1),
            owner=user,
        )
    )
    db.commit()
    db.expire_all()

    task = db.scalars(select(Task)).one()
    assert task.status is TaskStatus.DOING
    assert task.priority is TaskPriority.HIGH
    assert task.due_date == date(2026, 12, 1)
    assert task.owner.email == "ali@example.com"


def test_enum_values_are_stored_lowercase(db):
    user = make_user(db)
    db.add(Task(title="x", status=TaskStatus.DONE, owner=user))
    db.commit()

    row = db.execute(text("SELECT status, priority FROM tasks")).one()
    assert tuple(row) == ("done", "medium")


def test_invalid_status_is_rejected_by_database(db):
    user = make_user(db)
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO tasks (user_id, title, status, priority) "
                "VALUES (:uid, 'x', 'finished', 'low')"
            ),
            {"uid": user.id},
        )


def test_email_must_be_unique(db):
    make_user(db)
    db.add(User(email="ali@example.com", hashed_password="x"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_task_needs_existing_user(db):
    db.add(Task(title="orphan", user_id=999))
    with pytest.raises(IntegrityError):
        db.commit()


def test_deleting_user_deletes_their_tasks(db):
    user = make_user(db)
    other = make_user(db, "ayse@example.com")
    db.add_all([Task(title="a", owner=user), Task(title="b", owner=other)])
    db.commit()

    db.delete(user)
    db.commit()

    titles = db.scalars(select(Task.title)).all()
    assert titles == ["b"]


def test_database_cascade_works_without_orm(db):
    # the ON DELETE CASCADE rule itself, not just the ORM setting
    user = make_user(db)
    db.add(Task(title="a", owner=user))
    db.commit()

    db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
    db.commit()

    assert db.scalars(select(Task)).all() == []


def test_updated_at_changes_on_update(db):
    user = make_user(db)
    task = Task(title="old", owner=user)
    db.add(task)
    db.commit()
    created = task.created_at

    # set an old time first so the check does not depend on the clock
    old_time = datetime(2020, 1, 1, tzinfo=UTC)
    task.updated_at = old_time
    db.commit()

    task.title = "new"
    db.commit()
    db.expire_all()

    assert task.updated_at > old_time
    assert task.created_at == created


def test_timestamps_come_back_as_utc(db):
    user = make_user(db)
    db.add(Task(title="x", owner=user))
    db.commit()
    db.expire_all()

    task = db.scalars(select(Task)).one()
    assert task.created_at.tzinfo is UTC
    assert task.updated_at.tzinfo is UTC
    assert task.owner.created_at.tzinfo is UTC


def test_other_timezones_are_stored_as_utc(db):
    user = make_user(db)
    istanbul = timezone(timedelta(hours=3))
    task = Task(title="x", owner=user, created_at=datetime(2026, 5, 1, 15, 0, tzinfo=istanbul))
    db.add(task)
    db.commit()
    db.expire_all()

    assert task.created_at == datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    assert task.created_at.tzinfo is UTC


def test_naive_datetime_is_rejected(db):
    user = make_user(db)
    db.add(Task(title="x", owner=user, created_at=datetime(2026, 5, 1, 12, 0)))
    with pytest.raises(StatementError):
        db.commit()


def test_server_default_fills_timestamps(db):
    # rows inserted without the orm still get timestamps from the database
    user = make_user(db)
    db.execute(
        text(
            "INSERT INTO tasks (user_id, title, status, priority) "
            "VALUES (:uid, 'raw', 'todo', 'low')"
        ),
        {"uid": user.id},
    )
    db.commit()

    task = db.scalars(select(Task).where(Task.title == "raw")).one()
    assert task.created_at.tzinfo is UTC
    assert task.updated_at.tzinfo is UTC
    assert abs(datetime.now(UTC) - task.created_at) < timedelta(minutes=1)


def test_utc_type_handles_none_and_aware_values():
    # postgres gives back aware values, sqlite naive ones
    col_type = UTCDateTime()
    assert col_type.process_bind_param(None, None) is None
    assert col_type.process_result_value(None, None) is None
    istanbul = timezone(timedelta(hours=3))
    value = col_type.process_result_value(datetime(2026, 5, 1, 15, 0, tzinfo=istanbul), None)
    assert value == datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    assert value.tzinfo is UTC

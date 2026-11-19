from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import product
from typing import Annotated

import pytest
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import psycopg

from app.deps import DbSession, get_current_user, oauth2_scheme
from app.main import app
from app.models import Task, TaskPriority, TaskStatus, User
from app.routers.tasks import MAX_OFFSET, build_list_queries
from app.schemas import TaskSort


def day(month: int, d: int) -> datetime:
    return datetime(2026, month, d, tzinfo=UTC)


# fixed data so the expected order is easy to see.
# tasks c and d have the same created_at on purpose, to test the id tie-breaker
ALI_TASKS = [
    # title, status, priority, due_date, created_at
    ("a", "todo", "low", date(2026, 3, 1), day(1, 1)),
    ("b", "doing", "high", None, day(1, 3)),
    ("c", "done", "medium", date(2026, 1, 15), day(1, 2)),
    ("d", "todo", "high", date(2026, 2, 1), day(1, 2)),
    ("e", "todo", "medium", None, day(1, 4)),
]

# bob's tasks match every filter, so they would show up if isolation was broken
BOB_TASKS = [
    ("bob 1", "todo", "high", date(2025, 1, 1), day(1, 5)),
    ("bob 2", "doing", "low", None, day(1, 6)),
    ("bob 3", "done", "medium", date(2027, 1, 1), day(1, 1)),
    ("bob 4", "todo", "medium", None, day(1, 2)),
]


def add_tasks(db, email, rows):
    user = db.scalar(select(User).where(User.email == email))
    for title, status, priority, due_date, created_at in rows:
        db.add(
            Task(
                owner=user,
                title=title,
                status=TaskStatus(status),
                priority=TaskPriority(priority),
                due_date=due_date,
                created_at=created_at,
                updated_at=created_at,
            )
        )
    db.commit()


@dataclass
class Seeded:
    # auth headers for the two users
    ali: dict
    bob: dict


@pytest.fixture
def seeded(client, db, make_user) -> Seeded:
    users = Seeded(ali=make_user("ali@example.com"), bob=make_user("bob@example.com"))
    add_tasks(db, "ali@example.com", ALI_TASKS)
    add_tasks(db, "bob@example.com", BOB_TASKS)
    return users


def get_list(client, headers, **params):
    response = client.get("/tasks", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def titles(body) -> list[str]:
    return [task["title"] for task in body["items"]]


# shape and defaults


def test_defaults_are_echoed_back(client, seeded):
    body = get_list(client, seeded.ali)
    assert body["limit"] == 20
    assert body["offset"] == 0
    assert body["total"] == 5


def test_default_sort_is_newest_first(client, seeded):
    # c and d have the same created_at, d has the bigger id so it comes first
    assert titles(get_list(client, seeded.ali)) == ["e", "b", "d", "c", "a"]


# filters


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"status": "todo"}, ["a", "d", "e"]),
        ({"status": "doing"}, ["b"]),
        ({"status": "done"}, ["c"]),
        ({"priority": "high"}, ["b", "d"]),
        ({"priority": "medium"}, ["c", "e"]),
        ({"priority": "low"}, ["a"]),
        ({"status": "todo", "priority": "high"}, ["d"]),
        ({"status": "todo", "priority": "medium"}, ["e"]),
        ({"status": "done", "priority": "high"}, []),
    ],
)
def test_filters(client, seeded, params, expected):
    body = get_list(client, seeded.ali, sort="created_at", **params)
    assert sorted(titles(body)) == expected
    assert body["total"] == len(expected)


@pytest.mark.parametrize(
    "params, loc",
    [
        ({"status": "finished"}, "status"),
        ({"status": "TODO"}, "status"),
        ({"priority": "urgent"}, "priority"),
        ({"sort": "title"}, "sort"),
        ({"sort": "+due_date"}, "sort"),
        ({"sort": "--priority"}, "sort"),
        ({"sort": ""}, "sort"),
    ],
)
def test_invalid_filter_or_sort(client, seeded, params, loc):
    response = client.get("/tasks", params=params, headers=seeded.ali)
    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["query", loc]
    assert error["type"] == "enum"


@pytest.mark.parametrize(
    "query, name",
    [
        ("status=todo&status=done", "status"),
        ("priority=low&priority=low", "priority"),
        ("sort=due_date&sort=-priority", "sort"),
        ("limit=1&limit=2", "limit"),
        ("offset=0&offset=1", "offset"),
    ],
)
def test_repeated_param_is_rejected(client, seeded, query, name):
    response = client.get(f"/tasks?{query}", headers=seeded.ali)
    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {
                "type": "repeated_value",
                "loc": ["query", name],
                "msg": f"{name} can only be given once",
            }
        ]
    }


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer junk"}])
def test_repeated_param_without_valid_token_is_401(client, seeded, headers):
    response = client.get("/tasks?status=todo&status=done", headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_repeated_param_check_loads_the_user_once(client, seeded):
    calls = []

    def counting_get_current_user(
        token: Annotated[str | None, Depends(oauth2_scheme)], db: DbSession
    ):
        calls.append(token)
        return get_current_user(token, db)

    app.dependency_overrides[get_current_user] = counting_get_current_user
    assert get_list(client, seeded.ali)["total"] == 5
    assert len(calls) == 1

    response = client.get("/tasks?sort=due_date&sort=priority", headers=seeded.ali)
    assert response.json()["detail"][0]["type"] == "repeated_value"
    assert len(calls) == 2


def test_all_repeated_params_are_reported(client, seeded):
    response = client.get("/tasks?status=todo&status=done&sort=x&sort=y", headers=seeded.ali)
    assert response.status_code == 422
    locs = [error["loc"] for error in response.json()["detail"]]
    assert locs == [["query", "status"], ["query", "sort"]]


def test_other_case_of_a_param_name_is_ignored(client, seeded):
    # unknown names are ignored, like any other unknown parameter
    body = get_list(client, seeded.ali, STATUS="done")
    assert body["total"] == 5


def test_openapi_still_shows_single_values(client):
    params = client.get("/openapi.json").json()["paths"]["/tasks"]["get"]["parameters"]
    by_name = {param["name"]: param["schema"] for param in params}
    assert "array" not in str(by_name)
    assert by_name["sort"] == {"$ref": "#/components/schemas/TaskSort", "default": "-created_at"}


# sorting


@pytest.mark.parametrize(
    "sort, expected",
    [
        # no due date always goes last, ties on id follow the direction
        ("due_date", ["c", "d", "a", "b", "e"]),
        ("-due_date", ["a", "d", "c", "e", "b"]),
        # by rank low < medium < high, not by the text
        ("priority", ["a", "c", "e", "b", "d"]),
        ("-priority", ["d", "b", "e", "c", "a"]),
        # c and d were created at the same time, id decides
        ("created_at", ["a", "c", "d", "b", "e"]),
        ("-created_at", ["e", "b", "d", "c", "a"]),
    ],
)
def test_sort(client, seeded, sort, expected):
    body = get_list(client, seeded.ali, sort=sort)
    assert titles(body) == expected
    assert body["total"] == 5


def test_sort_with_filter(client, seeded):
    body = get_list(client, seeded.ali, status="todo", sort="-priority")
    assert titles(body) == ["d", "e", "a"]


def test_every_sort_value_is_in_openapi(client):
    params = client.get("/openapi.json").json()["paths"]["/tasks"]["get"]["parameters"]
    names = {param["name"] for param in params}
    assert {"status", "priority", "sort", "limit", "offset"} <= names
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert set(schemas["TaskSort"]["enum"]) == {s.value for s in TaskSort}


# pagination


@pytest.mark.parametrize("limit", [1, 100])
def test_limit_bounds_work(client, seeded, limit):
    body = get_list(client, seeded.ali, limit=limit)
    assert len(body["items"]) == min(limit, 5)
    assert body["limit"] == limit
    assert body["total"] == 5


def test_limit_and_offset(client, seeded):
    body = get_list(client, seeded.ali, sort="created_at", limit=2, offset=1)
    assert titles(body) == ["c", "d"]
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert body["total"] == 5


@pytest.mark.parametrize(
    "params, loc",
    [
        ({"limit": 0}, "limit"),
        ({"limit": 101}, "limit"),
        ({"limit": -1}, "limit"),
        ({"limit": "ten"}, "limit"),
        ({"limit": "1.5"}, "limit"),
        ({"offset": -1}, "offset"),
        ({"offset": "abc"}, "offset"),
        ({"offset": MAX_OFFSET + 1}, "offset"),
        ({"offset": 2**63}, "offset"),
        ({"offset": "9" * 40}, "offset"),
    ],
)
def test_invalid_pagination(client, seeded, params, loc):
    response = client.get("/tasks", params=params, headers=seeded.ali)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", loc]


def test_biggest_offset_is_fine(client, seeded):
    body = get_list(client, seeded.ali, offset=MAX_OFFSET)
    assert body["items"] == []
    assert body["total"] == 5


def test_offset_past_the_end(client, seeded):
    body = get_list(client, seeded.ali, offset=5)
    assert body["items"] == []
    assert body["total"] == 5
    assert body["offset"] == 5


@pytest.mark.parametrize("sort", [s.value for s in TaskSort])
def test_walking_pages_returns_every_task_once(client, seeded, sort):
    seen = []
    offset = 0
    while True:
        body = get_list(client, seeded.ali, sort=sort, limit=2, offset=offset)
        if not body["items"]:
            break
        seen += titles(body)
        offset += 2
    assert seen == titles(get_list(client, seeded.ali, sort=sort))
    assert sorted(seen) == ["a", "b", "c", "d", "e"]


# other users


def test_other_users_tasks_never_show_up(client, seeded):
    ali_headers, bob_headers = seeded.ali, seeded.bob
    ali_rows = {row[0]: row for row in ALI_TASKS}
    statuses = [None, "todo", "doing", "done"]
    priorities = [None, "low", "medium", "high"]

    for task_status, priority, sort in product(statuses, priorities, TaskSort):
        params = {"sort": sort.value, "limit": 100}
        if task_status:
            params["status"] = task_status
        if priority:
            params["priority"] = priority
        body = get_list(client, ali_headers, **params)

        expected = [
            title
            for title, row in ali_rows.items()
            if task_status in (None, row[1]) and priority in (None, row[2])
        ]
        assert sorted(titles(body)) == sorted(expected), params
        assert body["total"] == len(expected), params

    # and bob only sees his own
    body = get_list(client, bob_headers, limit=100)
    assert sorted(titles(body)) == ["bob 1", "bob 2", "bob 3", "bob 4"]
    assert body["total"] == 4


# postgres


def compile_for_postgres(query) -> str:
    dialect = postgresql.dialect()
    return str(query.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


def test_list_query_compiles_for_postgres():
    # there is no postgres in the tests, so at least check the sql it would get
    items, total = build_list_queries(
        7, TaskStatus.TODO, TaskPriority.HIGH, TaskSort.DUE_DATE_DESC, 20, 40
    )
    sql = " ".join(compile_for_postgres(items).split())
    assert "WHERE tasks.user_id = 7 AND tasks.status = 'todo' AND tasks.priority = 'high'" in sql
    assert sql.endswith(
        "ORDER BY tasks.due_date IS NULL, tasks.due_date DESC, tasks.id DESC LIMIT 20 OFFSET 40"
    )
    assert "NULLS" not in sql

    count_sql = " ".join(compile_for_postgres(total).split())
    assert count_sql.startswith("SELECT count(*)")
    assert "LIMIT" not in count_sql
    assert "ORDER BY" not in count_sql


def test_priority_sort_compiles_to_case_for_postgres():
    items, _ = build_list_queries(7, None, None, TaskSort.PRIORITY_DESC, 20, 0)
    sql = " ".join(compile_for_postgres(items).split())
    assert (
        "ORDER BY CASE WHEN (tasks.priority = 'low') THEN 1 "
        "WHEN (tasks.priority = 'medium') THEN 2 "
        "WHEN (tasks.priority = 'high') THEN 3 END DESC, tasks.id DESC"
    ) in sql
    # no filters, so only the user check
    assert "WHERE tasks.user_id = 7 ORDER BY" in sql


def test_runtime_postgres_sql_sends_offset_as_integer():
    # without literal_binds this is the sql psycopg really runs. for bigger
    # offsets sqlalchemy casts to BIGINT instead, see the test below
    items, _ = build_list_queries(7, None, None, TaskSort.CREATED_AT_DESC, 20, 40)
    sql = " ".join(str(items.compile(dialect=psycopg.dialect())).split())
    assert sql.endswith("LIMIT %(param_1)s::INTEGER OFFSET %(param_2)s::INTEGER")


def test_max_offset_fits_in_postgres_integer():
    assert MAX_OFFSET <= 2**31 - 1


@pytest.mark.parametrize("offset, cast", [(MAX_OFFSET, "INTEGER"), (MAX_OFFSET + 1, "BIGINT")])
def test_runtime_offset_cast_depends_on_size(offset, cast):
    # sqlalchemy picks the cast from the value, so offsets above 32 bits
    # would still work on postgres. MAX_OFFSET stays the smaller one
    items, _ = build_list_queries(7, None, None, TaskSort.CREATED_AT_DESC, 20, offset)
    sql = " ".join(str(items.compile(dialect=psycopg.dialect())).split())
    assert sql.endswith(f"OFFSET %(param_2)s::{cast}")

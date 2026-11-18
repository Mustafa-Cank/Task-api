from datetime import UTC, datetime

import pytest

from app.models import Task

NOT_FOUND = {"detail": "Task not found"}
EMPTY_LIST = {"items": [], "total": 0, "limit": 20, "offset": 0}


def create_task(client, headers, **fields):
    body = {"title": "Buy milk", **fields}
    response = client.post("/tasks", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


# create


def test_create_task_with_defaults(client, auth_headers):
    response = client.post("/tasks", json={"title": "Buy milk"}, headers=auth_headers)
    assert response.status_code == 201
    task = response.json()
    assert task["title"] == "Buy milk"
    assert task["status"] == "todo"
    assert task["priority"] == "medium"
    assert task["description"] is None
    assert task["due_date"] is None
    assert task["created_at"] and task["updated_at"]
    assert set(task) == {
        "id",
        "title",
        "description",
        "status",
        "priority",
        "due_date",
        "created_at",
        "updated_at",
    }


def test_create_task_with_all_fields(client, auth_headers):
    task = create_task(
        client,
        auth_headers,
        title="  Write report  ",
        description="Q3 numbers",
        status="doing",
        priority="high",
        due_date="2026-12-01",
    )
    assert task["title"] == "Write report"
    assert task["description"] == "Q3 numbers"
    assert task["status"] == "doing"
    assert task["priority"] == "high"
    assert task["due_date"] == "2026-12-01"


def test_create_task_sets_location_header(client, auth_headers):
    response = client.post("/tasks", json={"title": "x"}, headers=auth_headers)
    task_id = response.json()["id"]
    location = response.headers["Location"]
    assert location == f"/tasks/{task_id}"
    assert client.get(location, headers=auth_headers).json()["id"] == task_id


def test_location_header_ignores_the_host_header(client, auth_headers):
    headers = {**auth_headers, "Host": "evil.example"}
    response = client.post("/tasks", json={"title": "x"}, headers=headers)
    assert response.headers["Location"] == f"/tasks/{response.json()['id']}"


def test_title_of_200_characters_is_ok(client, auth_headers):
    # spaces around are stripped before the length is checked
    task = create_task(client, auth_headers, title="  " + "a" * 200 + "  ")
    assert task["title"] == "a" * 200


@pytest.mark.parametrize(
    "body, field, error_type",
    [
        ({}, "title", "missing"),
        ({"title": ""}, "title", "string_too_short"),
        ({"title": "   "}, "title", "string_too_short"),
        ({"title": "a" * 201}, "title", "string_too_long"),
        ({"title": None}, "title", "string_type"),
        ({"title": "\u200b"}, "title", "value_error"),
        ({"title": " \u200b\ufeff "}, "title", "value_error"),
        ({"title": "a\x00b"}, "title", "value_error"),
        ({"title": "a\nb"}, "title", "value_error"),
        ({"title": "a\x1bb"}, "title", "value_error"),
        # NEL, line separator and paragraph separator
        ({"title": "a" + chr(0x85) + "b"}, "title", "value_error"),
        ({"title": "a" + chr(0x2028) + "b"}, "title", "value_error"),
        ({"title": "a" + chr(0x2029) + "b"}, "title", "value_error"),
        ({"title": "x", "status": "finished"}, "status", "enum"),
        ({"title": "x", "priority": "urgent"}, "priority", "enum"),
        ({"title": "x", "due_date": "01/12/2026"}, "due_date", "date_from_datetime_parsing"),
        ({"title": "x", "due_date": "2026-13-01"}, "due_date", "date_from_datetime_parsing"),
        ({"title": "x", "owner": "someone"}, "owner", "extra_forbidden"),
        ({"title": "x", "user_id": 2}, "user_id", "extra_forbidden"),
        ({"title": "x", "description": "a" * 5001}, "description", "string_too_long"),
        ({"title": "x", "description": "a\x00b"}, "description", "value_error"),
        ({"title": "x", "description": "a\x07b"}, "description", "value_error"),
    ],
)
def test_create_task_invalid_input(client, auth_headers, body, field, error_type):
    response = client.post("/tasks", json=body, headers=auth_headers)
    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["body", field]
    assert error["type"] == error_type


def test_control_character_error_is_clear(client, auth_headers):
    response = client.post("/tasks", json={"title": "a\x00b"}, headers=auth_headers)
    assert "control characters" in response.json()["detail"][0]["msg"]
    response = client.post("/tasks", json={"title": "\u200b"}, headers=auth_headers)
    assert "can not be empty" in response.json()["detail"][0]["msg"]


def test_title_with_zero_width_character_inside_is_ok(client, auth_headers):
    task = create_task(client, auth_headers, title="a\u200bb")
    assert task["title"] == "a\u200bb"


def test_description_allows_newlines_and_tabs(client, auth_headers):
    text = "line 1\r\nline 2\n\tindented"
    assert create_task(client, auth_headers, description=text)["description"] == text


def test_description_of_5000_characters_is_ok(client, auth_headers):
    task = create_task(client, auth_headers, description="a" * 5000)
    assert len(task["description"]) == 5000


# auth


@pytest.mark.parametrize(
    "method, url",
    [
        ("post", "/tasks"),
        ("get", "/tasks"),
        ("get", "/tasks/1"),
        ("patch", "/tasks/1"),
        ("delete", "/tasks/1"),
    ],
)
def test_task_endpoints_need_a_token(client, method, url):
    kwargs = {"json": {"title": "x"}} if method in ("post", "patch") else {}
    response = client.request(method, url, **kwargs)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


# list and get


def test_list_is_empty_for_new_user(client, auth_headers):
    response = client.get("/tasks", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == EMPTY_LIST


def test_list_shows_only_my_tasks(client, make_user):
    me = make_user("ali@example.com")
    other = make_user("ayse@example.com")
    mine = [create_task(client, me, title=f"mine {i}")["id"] for i in range(3)]
    create_task(client, other, title="not mine")

    body = client.get("/tasks", headers=me).json()
    assert body["total"] == 3
    # newest first by default
    assert [task["id"] for task in body["items"]] == mine[::-1]

    body = client.get("/tasks", headers=other).json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "not mine"


def test_get_my_task(client, auth_headers):
    task = create_task(client, auth_headers, description="2 litres")
    response = client.get(f"/tasks/{task['id']}", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == task


def test_get_missing_task(client, auth_headers):
    response = client.get("/tasks/999", headers=auth_headers)
    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("task_id", ["0", "-1", str(2**31), str(2**63), "9" * 40])
def test_out_of_range_id_is_404(client, auth_headers, task_id):
    for method in ("get", "patch", "delete"):
        kwargs = {"json": {}} if method == "patch" else {}
        response = client.request(method, f"/tasks/{task_id}", headers=auth_headers, **kwargs)
        assert response.status_code == 404, (method, task_id)
        assert response.json() == NOT_FOUND


@pytest.mark.parametrize("task_id", ["abc", "1.5"])
def test_non_integer_id_is_422(client, auth_headers, task_id):
    assert client.get(f"/tasks/{task_id}", headers=auth_headers).status_code == 422


# update


def test_partial_update_changes_only_sent_fields(client, auth_headers):
    task = create_task(client, auth_headers, description="2 litres", due_date="2026-12-01")
    response = client.patch(f"/tasks/{task['id']}", json={"status": "done"}, headers=auth_headers)
    assert response.status_code == 200
    updated = response.json()
    assert updated["status"] == "done"
    for field in ("title", "description", "priority", "due_date", "created_at"):
        assert updated[field] == task[field]


def test_update_all_fields(client, auth_headers):
    task = create_task(client, auth_headers)
    body = {
        "title": " New title ",
        "description": "new",
        "status": "doing",
        "priority": "low",
        "due_date": "2027-01-31",
    }
    updated = client.patch(f"/tasks/{task['id']}", json=body, headers=auth_headers).json()
    assert updated["title"] == "New title"
    assert updated["description"] == "new"
    assert updated["status"] == "doing"
    assert updated["priority"] == "low"
    assert updated["due_date"] == "2027-01-31"


def test_null_clears_description_and_due_date(client, auth_headers):
    task = create_task(client, auth_headers, description="2 litres", due_date="2026-12-01")
    response = client.patch(
        f"/tasks/{task['id']}",
        json={"description": None, "due_date": None},
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.json()["description"] is None
    assert response.json()["due_date"] is None


@pytest.mark.parametrize(
    "body, error_type",
    [
        ({"title": None}, "string_type"),
        ({"status": None}, "enum"),
        ({"priority": None}, "enum"),
        ({"title": "   "}, "string_too_short"),
        ({"title": "a" * 201}, "string_too_long"),
        ({"title": "\u200b"}, "value_error"),
        ({"title": "a\x00b"}, "value_error"),
        ({"title": "a" + chr(0x85) + "b"}, "value_error"),
        ({"title": "a" + chr(0x2028) + "b"}, "value_error"),
        ({"title": "a" + chr(0x2029) + "b"}, "value_error"),
        ({"status": "finished"}, "enum"),
        ({"priority": "urgent"}, "enum"),
        ({"due_date": "tomorrow"}, "date_from_datetime_parsing"),
        ({"description": "a" * 5001}, "string_too_long"),
        ({"description": "a\x00b"}, "value_error"),
        ({"user_id": 2}, "extra_forbidden"),
    ],
)
def test_update_invalid_input(client, auth_headers, body, error_type):
    task = create_task(client, auth_headers)
    response = client.patch(f"/tasks/{task['id']}", json=body, headers=auth_headers)
    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["body", *body]
    assert error["type"] == error_type
    # nothing changed
    assert client.get(f"/tasks/{task['id']}", headers=auth_headers).json() == task


def test_update_with_all_required_fields_null(client, auth_headers):
    task = create_task(client, auth_headers)
    body = {"title": None, "status": None, "priority": None}
    response = client.patch(f"/tasks/{task['id']}", json=body, headers=auth_headers)
    assert response.status_code == 422
    locs = {tuple(error["loc"]) for error in response.json()["detail"]}
    assert locs == {("body", "title"), ("body", "status"), ("body", "priority")}
    assert client.get(f"/tasks/{task['id']}", headers=auth_headers).json() == task


def test_empty_update_changes_nothing(client, auth_headers):
    task = create_task(client, auth_headers, description="2 litres")
    response = client.patch(f"/tasks/{task['id']}", json={}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == task


def test_update_moves_updated_at(client, db, auth_headers):
    task = create_task(client, auth_headers)
    # set an old time first so the check does not depend on the clock
    old_time = datetime(2020, 1, 1, tzinfo=UTC)
    db.get(Task, task["id"]).updated_at = old_time
    db.commit()

    updated = client.patch(
        f"/tasks/{task['id']}", json={"title": "new"}, headers=auth_headers
    ).json()
    assert datetime.fromisoformat(updated["updated_at"]) > old_time
    assert updated["created_at"] == task["created_at"]


# delete


def test_delete_task(client, auth_headers):
    task = create_task(client, auth_headers)
    response = client.delete(f"/tasks/{task['id']}", headers=auth_headers)
    assert response.status_code == 204
    assert response.content == b""

    assert client.get(f"/tasks/{task['id']}", headers=auth_headers).status_code == 404
    assert client.get("/tasks", headers=auth_headers).json() == EMPTY_LIST


def test_delete_missing_task(client, auth_headers):
    response = client.delete("/tasks/999", headers=auth_headers)
    assert response.status_code == 404
    assert response.json() == NOT_FOUND


# other users


def test_other_user_can_not_touch_my_task(client, db, make_user):
    alice = make_user("ali@example.com")
    bob = make_user("bob@example.com")
    task = create_task(client, alice, description="private")
    url = f"/tasks/{task['id']}"

    # what bob gets for a task id that does not exist at all
    missing = client.get("/tasks/999", headers=bob)

    attempts = [
        client.get(url, headers=bob),
        client.patch(url, json={"title": "hacked", "status": "done"}, headers=bob),
        client.delete(url, headers=bob),
    ]
    for response in attempts:
        assert response.status_code == 404
        assert response.json() == NOT_FOUND
        # same body as a missing task, so bob can't tell the task exists
        assert response.content == missing.content

    # alice still has the task, unchanged
    assert client.get(url, headers=alice).json() == task
    assert client.get("/tasks", headers=alice).json()["total"] == 1

    db.expire_all()
    row = db.get(Task, task["id"])
    assert row is not None
    assert row.title == "Buy milk"
    assert row.status == "todo"
    assert row.description == "private"


def test_my_list_never_shows_other_users_tasks(client, make_user):
    alice = make_user("ali@example.com")
    bob = make_user("bob@example.com")
    create_task(client, bob, title="bob 1")
    create_task(client, bob, title="bob 2")

    assert client.get("/tasks", headers=alice).json() == EMPTY_LIST
    titles = [t["title"] for t in client.get("/tasks", headers=bob).json()["items"]]
    assert titles == ["bob 2", "bob 1"]


def test_openapi_update_fields_that_can_not_be_null(client):
    props = client.get("/openapi.json").json()["components"]["schemas"]["TaskUpdate"]["properties"]
    for field in ("title", "status", "priority"):
        assert "null" not in str(props[field]), field
    for field in ("description", "due_date"):
        assert {"type": "null"} in props[field]["anyOf"], field
